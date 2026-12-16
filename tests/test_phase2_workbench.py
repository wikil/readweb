import asyncio
import json
import os
import socket
import subprocess
import sys
from threading import Event
from urllib.parse import urlencode

import httpx
import pytest
from conftest import FIXTURES
from fastapi.testclient import TestClient
from phase2_replay import Replay, result
from pypdf import PdfWriter
from test_phase1_integrity import line, text_page

from readweb.app.web import create_app
from readweb.core.config import load_config
from readweb.core.models import DocumentMeta, PageResult, Slice
from readweb.core.store import Store, write_model
from readweb.pipeline.scheduler import cursor_order

ORIGIN = {"Origin": "http://localhost"}
UPLOAD = {**ORIGIN, "Content-Type": "application/pdf", "X-Filename": "test.pdf"}


async def eventually(test, timeout=8):
    async with asyncio.timeout(timeout):
        while not test():
            await asyncio.sleep(0.01)


class Feed:
    """Collect actual FastAPI SSE frames using an in-process ASGI connection."""

    def __init__(self, app, path, params):
        self.frames = asyncio.Queue()
        self.disconnect = asyncio.Event()

        async def send(message):
            if message["type"] == "http.response.body":
                await self.frames.put(message.get("body", b"").decode())
            elif message["type"] == "http.response.start":
                assert message["status"] == 200
                assert (b"x-accel-buffering", b"no") in message["headers"]

        received = False

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": b""}
            await self.disconnect.wait()
            return {"type": "http.disconnect"}

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": urlencode(params).encode(),
            "root_path": "",
            "headers": [(b"host", b"localhost")],
            "client": ("127.0.0.1", 12345),
            "server": ("localhost", 80),
        }
        self.task = asyncio.create_task(app(scope, receive, send))

    async def next(self, event, predicate=lambda _: True):
        async with asyncio.timeout(8):
            while True:
                body = await self.frames.get()
                for frame in body.split("\n\n"):
                    if frame.startswith(f"event: {event}\n"):
                        payload = json.loads(frame.split("\ndata: ", 1)[1])
                        if predicate(payload):
                            return payload

    async def close(self):
        self.disconnect.set()
        await asyncio.wait_for(self.task, 4)


async def upload(client, path=FIXTURES / "flow.pdf"):
    response = await client.post("/api/docs", headers=UPLOAD, content=path.read_bytes())
    assert response.status_code == 201, response.text
    return response.json()["doc_id"]


def metadata(root, docid):
    return DocumentMeta.model_validate_json((root / docid / "meta.json").read_bytes())


def test_local_security_denies_untrusted_requests_before_scheduling(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as client:
        for headers in [
            {"Host": "evil.com"},
            {"X-Forwarded-For": "127.0.0.1"},
            {"Forwarded": "for=127.0.0.1"},
        ]:
            response = client.get("/", headers=headers)
            assert response.status_code == 403
            assert response.headers["x-frame-options"] == "DENY"
            assert (
                response.headers["content-security-policy"] == "frame-ancestors 'none'"
            )
        for origin in ["https://example.test", "http://localhost:9999", None]:
            headers = {"Origin": origin} if origin else {}
            assert (
                client.post(
                    "/api/docs/0123456789ab/cursor", headers=headers, json={}
                ).status_code
                == 403
            )
        url = "/api/docs/0123456789ab/chapters/full/events?gen=1"
        assert (
            client.get(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        )
        for path in [
            "/assets/0123456789ab/pages/1",
            "/read/0123456789ab",
            "/static/reader.js",
        ]:
            cross_site = client.get(
                path,
                headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"},
            )
            assert cross_site.status_code == 403
            assert cross_site.headers["cross-origin-resource-policy"] == "same-origin"
        navigation = client.get(
            "/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        )
        assert (
            navigation.status_code == 200
            and navigation.headers["cross-origin-resource-policy"] == "same-origin"
        )
        assert not app.state.scheduler.pending and not app.state.scheduler.watchers


def test_auth_binding_key_reset_ssrf_and_session_revocation(tmp_path, monkeypatch):
    monkeypatch.setenv("READWEB_AUTH_TOKEN", "private-test-token")
    getaddrinfo = socket.getaddrinfo

    def test_dns(host, port, *args, **kwargs):
        return getaddrinfo(
            "8.8.8.8" if host.endswith(".example") else host, port, *args, **kwargs
        )

    monkeypatch.setattr(socket, "getaddrinfo", test_dns)
    app = create_app(tmp_path, host="0.0.0.0", public_origin="https://reader.example")
    origin = {"Origin": "https://reader.example"}
    bearer = {**origin, "Authorization": "Bearer private-test-token"}
    with TestClient(app, base_url="https://reader.example") as client:
        assert client.get("/api/settings").status_code == 401
        assert client.get("/login").status_code == 200
        login = client.post(
            "/login", headers=origin, json={"token": "private-test-token"}
        )
        assert login.status_code == 200
        assert all(
            flag in login.headers["set-cookie"].lower()
            for flag in ("httponly", "secure", "samesite=lax")
        )
        old_cookie = client.cookies.get("readweb_session")
        body = {
            "base_url": "https://engine.example/v1",
            "enabled": True,
            "max_concurrency": 2,
            "api_key": "must-not-leak-ABCD",
            "acknowledge_privacy": True,
        }
        assert (
            client.post("/api/settings", headers=origin, json=body).status_code == 200
        )
        view = client.get("/api/settings").json()
        assert view["has_api_key"] and view["api_key_tail"] == "••••ABCD"
        assert "must-not-leak" not in json.dumps(view)
        del body["api_key"]
        body["base_url"] = "https://other.example/v1"
        client.post("/api/settings", headers=origin, json=body).raise_for_status()
        config = load_config(tmp_path)
        assert config.oxr.api_key is None and config.oxr.privacy_acknowledged_at is None
        assert (tmp_path / "config.json").stat().st_mode & 0o777 == 0o600
        assert (tmp_path / ".session_secret").stat().st_mode & 0o777 == 0o600
        for endpoint in ["http://127.0.0.1/v1", "http://169.254.169.254/v1"]:
            body["base_url"] = endpoint
            assert (
                client.post("/api/settings", headers=bearer, json=body).status_code
                == 422
            )
            # A config written by an older deployment must be checked at request time too.
            config.oxr.base_url = endpoint
            write_model(tmp_path / "config.json", config)
            assert (
                client.post("/api/settings/test-engine", headers=bearer).status_code
                == 422
            )
        assert client.post("/logout", headers=origin).status_code == 200
        assert (
            client.get(
                "/api/settings", headers={"Cookie": f"readweb_session={old_cookie}"}
            ).status_code
            == 401
        )
        assert client.get("/api/settings", headers=bearer).status_code == 200
        for _ in range(6):
            assert (
                client.post(
                    "/login", headers=origin, json={"token": "private-test-token"}
                ).status_code
                == 200
            )
        codes = [
            client.post("/login", headers=origin, json={"token": "bad"}).status_code
            for _ in range(6)
        ]
        assert codes == [401, 401, 401, 401, 401, 429]


def test_nonloopback_cli_refuses_start_without_token(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("READWEB_AUTH_")}
    run = subprocess.run(
        [
            sys.executable,
            "-c",
            "from readweb.app.cli import main; main()",
            "serve",
            "--host",
            "0.0.0.0",
            "--no-open",
            "--store",
            str(tmp_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert run.returncode != 0 and "requires READWEB_AUTH_TOKEN" in run.stderr


def test_streaming_limit_stops_before_final_chunk_and_page_limit(tmp_path):
    async def run():
        app = create_app(tmp_path, upload_limit=10)
        consumed = []

        async def stream():
            for n, data in enumerate((b"123456", b"789abc", b"remaining")):
                consumed.append(n)
                yield data

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://localhost"
        ) as client:
            response = await client.post("/api/docs", headers=UPLOAD, content=stream())
            assert response.status_code == 413 and consumed == [0, 1]
            assert list((tmp_path / ".uploads").iterdir()) == []
        app = create_app(tmp_path, page_limit=1)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://localhost"
        ) as client:
            response = await client.post(
                "/api/docs",
                headers=UPLOAD,
                content=(FIXTURES / "flow.pdf").read_bytes(),
            )
            assert response.status_code == 413
            assert not list(tmp_path.glob("*/meta.json")) and not list(
                (tmp_path / ".uploads").iterdir()
            )

    asyncio.run(run())


def test_delete_stops_active_index_build_before_renaming(tmp_path, monkeypatch):
    from time import monotonic, sleep

    from readweb.adapters.pdf import textlayer
    from readweb.adapters.pdf.adapter import check_scan

    entered = Event()

    def delayed_index(_path, _meta, should_stop):
        entered.set()
        deadline = monotonic() + 5
        while not should_stop() and monotonic() < deadline:
            sleep(0.01)
        check_scan(should_stop)
        raise AssertionError("The deletion must cancel the index build")

    monkeypatch.setattr(textlayer, "build", delayed_index)

    async def run():
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client)
            await eventually(entered.is_set)
            async with asyncio.timeout(2):
                response = await client.delete(f"/api/docs/{did}", headers=ORIGIN)
            assert response.status_code == 200
            await eventually(
                lambda: not app.state.scheduler.trash and not app.state.scheduler.builds
            )
            assert not (tmp_path / did).exists() and not list(tmp_path.glob(".trash-*"))

    asyncio.run(run())


def test_force_supersedes_inflight_and_delete_leaves_no_orphan(tmp_path):
    started, release, delete_started, delete_release = (
        Event(),
        Event(),
        Event(),
        Event(),
    )

    def respond(_, page, attempt):
        if page == 1 and attempt == 1:
            started.set()
            assert release.wait(5)
            return result(page, "Stale attempt.")
        if page == 2:
            delete_started.set()
            assert delete_release.wait(5)
        return result(page, "Fresh generation.")

    replay = Replay(respond, network_pool=True, concurrency=2)

    async def run():
        app = create_app(tmp_path, resolve_engine=replay.resolve)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client)
            url = f"/api/docs/{did}/reparse"
            path = tmp_path / did / "engines" / replay.info.namespace
            (
                await client.post(
                    url, headers=ORIGIN, json={"chapter_slug": "full", "page": 1}
                )
            ).raise_for_status()
            await eventually(started.is_set)
            (
                await client.post(
                    url, headers=ORIGIN, json={"chapter_slug": "full", "page": 1}
                )
            ).raise_for_status()
            raw = path / "raw/p0001.json"
            await eventually(raw.exists)
            release.set()
            await eventually(lambda: not app.state.scheduler.active)
            assert (
                "Fresh generation" in raw.read_text() and "Stale" not in raw.read_text()
            )
            assert replay.calls[1] == 2
            (
                await client.post(
                    url, headers=ORIGIN, json={"chapter_slug": "full", "page": 2}
                )
            ).raise_for_status()
            await eventually(delete_started.is_set)
            # Connect as a real SSE reader and verify the tombstone broadcast.
            feed = Feed(
                app,
                f"/api/docs/{did}/chapters/full/events",
                {"gen": 1, "slots": "p0002:full"},
            )
            await feed.next("status")
            killed = await client.delete(f"/api/docs/{did}", headers=ORIGIN)
            assert killed.status_code == 200
            await feed.next("gone")
            await feed.close()
            delete_release.set()
            await eventually(
                lambda: not app.state.scheduler.active and not app.state.scheduler.trash
            )
            assert not (tmp_path / did).exists() and not list(tmp_path.glob(".trash-*"))

    try:
        asyncio.run(run())
    finally:
        release.set()
        delete_release.set()


@pytest.mark.parametrize("kind, attempts", [("transient", 3), ("rate_limited", 5)])
def test_transient_failure_holds_and_reconnect_catches_both_cold_pages(
    tmp_path, kind, attempts
):
    def respond(_, page, attempt):
        if page == 2 and attempt <= attempts:
            return result(page, "", kind)
        return result(page, "An ex-" if page == 1 else "ample ends.")

    replay = Replay(respond, network_pool=True, concurrency=2)

    async def run():
        app = create_app(tmp_path, resolve_engine=replay.resolve, retry_delay=0.001)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client)
            base = f"/api/docs/{did}"
            path = tmp_path / did / "engines" / replay.info.namespace
            feed = Feed(
                app,
                base + "/chapters/full/events",
                {"gen": 1, "slots": "p0001:full,p0002:full", "client_id": "tab"},
            )
            await feed.next("status")
            (
                await client.post(
                    base + "/cursor",
                    headers=ORIGIN,
                    json={"client_id": "tab", "page": 1, "chapter_slug": "full"},
                )
            ).raise_for_status()
            await feed.next(
                "status", lambda data: data["pages"].get("2") == "transient_failed"
            )
            # Scrolling back must not silently spend a new retry budget.
            for page in [2, 1]:
                response = await client.post(
                    base + "/cursor",
                    headers=ORIGIN,
                    json={"client_id": "tab", "page": page, "chapter_slug": "full"},
                )
                response.raise_for_status()
            scheduler = app.state.scheduler
            key = did, replay.info.namespace, 2
            assert key not in scheduler.pending
            assert scheduler.status[key] == "transient_failed"
            assert replay.calls[2] == attempts
            assert (
                not (path / "raw/p0002.json").exists()
                and not (path / "slices/p0002.json").exists()
            )
            pending = await client.get(f"/read/{did}/full")
            assert (
                'data-slot="p0001:hold"' in pending.text
                and "ample ends." not in pending.text
            )
            await feed.close()
            (
                await client.post(
                    base + "/reparse",
                    headers=ORIGIN,
                    json={"chapter_slug": "full", "page": 2},
                )
            ).raise_for_status()
            await eventually(lambda: (path / "slices/p0002.json").exists())
            for slots in ["p0001:hold,p0002:full", "p0001:full,p0002:full"]:
                resumed = Feed(
                    app, base + "/chapters/full/events", {"gen": 1, "slots": slots}
                )
                unlock = await resumed.next("unlock")
                assert len(unlock["batches"]) == 1
                batch = unlock["batches"][0]
                assert batch["replace_slots"] == slots.split(",")
                assert "An ex<a " in batch["html"] and "ample ends." in batch["html"]
                assert 'data-slot="' not in batch["html"]
                await resumed.close()

    asyncio.run(run())


def test_cursor_jump_preempts_queued_pages_keeps_pinned_and_persists_progress(tmp_path):
    writer = PdfWriter()
    for n in range(85):
        text_page(
            writer,
            [
                line(
                    48,
                    710,
                    "continues from a previous page." if n == 79 else "A new page.",
                )
            ],
        )
    pdf = tmp_path / "long.pdf"
    writer.write(pdf)
    start, release = Event(), Event()

    def respond(_, page, attempt):
        if page == 10 and attempt == 1:
            start.set()
            assert release.wait(5)
        return result(page, "Synthetic parser output.")

    replay = Replay(respond, network_pool=True)

    async def run():
        root = tmp_path / "store"
        app = create_app(root, resolve_engine=replay.resolve)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client, pdf)
            meta = metadata(root, did)
            base = f"/api/docs/{did}"
            old = next(c for c in meta.chapters if c.start_page <= 10 <= c.end_page)
            new = next(c for c in meta.chapters if c.start_page <= 80 <= c.end_page)

            async def move(page, ch, hidden=False):
                return await client.post(
                    base + "/cursor",
                    headers=ORIGIN,
                    json={
                        "chapter_slug": ch.slug,
                        "client_id": "navigation",
                        "page": page,
                        "hidden": hidden,
                    },
                )

            (await move(10, old)).raise_for_status()
            await eventually(start.is_set)
            (
                await client.post(
                    base + "/reparse",
                    headers=ORIGIN,
                    json={"chapter_slug": old.slug, "page": 5},
                )
            ).raise_for_status()
            (await move(80, new)).raise_for_status()
            release.set()
            await eventually(
                lambda: replay.calls[80] and replay.calls[79] and replay.calls[5]
            )
            assert not replay.calls[11] and not replay.calls[9]
            ordered = [page for page, _, _ in replay.timeline]
            assert ordered[:3] == [10, 80, 79]
            assert list(cursor_order(10, 1, 20, None))[:3] == [(0, 10), (0, 11), (0, 9)]
            data = {
                "chapter_slug": new.slug,
                "page": 80,
                "page_offset": 0.25,
                "updated_at": "2026-12-08T12:00:00Z",
            }
            (
                await client.post(base + "/progress", headers=ORIGIN, json=data)
            ).raise_for_status()
            path = root / did
            progress = Store.read_state(path).progress
            assert progress and (progress.page, progress.page_offset) == (80, 0.25)
            assert isinstance(
                Slice.model_validate_json(
                    (
                        path
                        / "engines"
                        / replay.info.namespace
                        / "slices"
                        / "p0080.json"
                    ).read_bytes()
                ),
                Slice,
            )
            sl = PageResult.model_validate_json(
                (
                    path / "engines" / replay.info.namespace / "raw" / "p0080.json"
                ).read_bytes()
            )
            assert sl.status == "ok"

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_coalesced_commits_and_render_generation_invalidate_old_tab(tmp_path):
    retrying, allow_retry = Event(), Event()

    def replay_result(_, n, attempt):
        if n == 1 and attempt == 2:
            retrying.set()
            assert allow_retry.wait(5)
            return result(n, "Updated beginning")
        return result(n, "The beginning" if n == 1 else "finishes here.")

    replay = Replay(replay_result, network_pool=True, concurrency=2)

    async def run():
        app = create_app(tmp_path, resolve_engine=replay.resolve)
        scheduler = app.state.scheduler
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client)
            base = f"/api/docs/{did}"
            path = tmp_path / did / "engines" / replay.info.namespace
            await eventually(lambda: did not in scheduler.builds)
            feed = Feed(
                app,
                base + "/chapters/full/events",
                {"gen": 1, "slots": "p0001:full,p0002:full"},
            )
            await feed.next("status")
            notify = scheduler.notify
            # Deliver both completion signals in one wakeup, as when the browser is busy.
            scheduler.notify = lambda _doc_id: None
            (
                await client.post(
                    base + "/reparse",
                    headers=ORIGIN,
                    json={
                        "chapter_slug": "full",
                        "action": "remaining",
                        "limit": 2,
                    },
                )
            ).raise_for_status()
            await eventually(
                lambda: all(
                    (path / "slices" / f"p{n:04}.json").exists() for n in (1, 2)
                )
            )
            scheduler.notify = notify
            notify(did)
            event = await feed.next("unlock")
            assert len(event["batches"]) == 1
            assert event["batches"][0]["replace_slots"] == ["p0001:full", "p0002:full"]

            response = await client.post(
                base + "/reparse",
                headers=ORIGIN,
                json={
                    "chapter_slug": "full",
                    "page": 1,
                    "action": "retry",
                },
            )
            assert response.json() == {"queued": 1, "render_gen": 2, "reload": True}
            await feed.next("invalidate")
            await feed.close()
            await eventually(retrying.is_set)
            assert "The beginning" in (path / "raw/p0001.json").read_text()
            new_reader = await client.get(f"/read/{did}/full")
            assert (
                'data-render-gen="2"' in new_reader.text
                and 'data-slot="p0001:full"' in new_reader.text
            )
            allow_retry.set()
            await eventually(
                lambda: "Updated beginning" in (path / "raw/p0001.json").read_text()
            )

    try:
        asyncio.run(run())
    finally:
        allow_retry.set()


def test_cursor_disconnect_expires_only_unstarted_cursor_jobs(tmp_path):
    scheduled, release = Event(), Event()
    source = tmp_path / "three-pages.pdf"
    writer = PdfWriter()
    for _ in range(3):
        text_page(writer, [line(48, 710, "Synthetic test page.")])
    writer.write(source)

    def response(_, n, attempt):
        if n == 1 and attempt == 1:
            scheduled.set()
            assert release.wait(5)
        return result(n, "Synthetic result.")

    replay = Replay(response, network_pool=True)

    async def run():
        app = create_app(tmp_path, resolve_engine=replay.resolve)
        scheduler = app.state.scheduler
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client, source)
            base = f"/api/docs/{did}"
            feed = Feed(
                app,
                base + "/chapters/full/events",
                {
                    "gen": 1,
                    "slots": "p0001:full,p0002:full,p0003:full",
                    "client_id": "tab",
                },
            )
            await feed.next("status")
            (
                await client.post(
                    base + "/cursor",
                    headers=ORIGIN,
                    json={
                        "chapter_slug": "full",
                        "page": 1,
                        "client_id": "tab",
                    },
                )
            ).raise_for_status()
            await eventually(scheduled.is_set)
            assert any(
                job.page == 2 and job.pinned is None
                for job in scheduler.pending.values()
            )
            (
                await client.post(
                    base + "/reparse",
                    headers=ORIGIN,
                    json={
                        "chapter_slug": "full",
                        "page": 3,
                    },
                )
            ).raise_for_status()
            await feed.close()
            await eventually(lambda: (did, "tab") not in scheduler.expiry, timeout=4)
            assert any(
                job.page == 3 and job.pinned and not job.owners
                for job in scheduler.pending.values()
            )
            assert not any(job.page == 2 for job in scheduler.pending.values())
            release.set()
            await eventually(lambda: replay.calls[3] == 1)
            assert not replay.calls[2]

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_engine_rate_limit_cooldown_and_additive_recovery(tmp_path, monkeypatch):
    from readweb.pipeline import scheduler

    replay = Replay(network_pool=True, concurrency=4)
    queue = scheduler.CursorScheduler(tmp_path, replay.resolve)
    info = replay.info
    other = info.model_copy(update={"name": "other"})
    ns = info.namespace
    monkeypatch.setattr(scheduler, "monotonic", lambda: 100.0)
    meta = DocumentMeta.model_construct(doc_id="a")
    job = scheduler.Job(
        tmp_path, meta, replay.resolve(tmp_path), 1, 0, pinned=(0, 0, 0)
    )
    sibling = scheduler.Job(tmp_path, meta, replay.resolve(tmp_path), 2, 0)
    limited = result(1, "", "rate_limited")
    success = result(1, "Success.")
    for base in [5, 10, 20, 40]:
        queue._backoff(job, limited)
        assert 100 + base <= job.due <= 100 + base * 1.25
        assert queue.pending.pop(job.key) is job
        assert queue._due(sibling) == job.due
    queue._backoff(sibling, limited.model_copy(update={"retry_after": 3}))
    assert sibling.key not in queue.status and sibling.key not in queue.pending
    assert sibling.due == 103 and queue._due(sibling) == job.due
    assert not queue._eligible(sibling, job.due - 0.01)
    assert queue._capacity(other) == 4
    assert queue._capacity(info) == 1
    queue.active[job.key, 0] = job
    assert not queue._eligible(sibling, job.due)
    for _ in range(4):
        queue._record_response(info, success, 99)
    assert queue.recovery[ns].successes == 0
    queue._record_response(info, success, job.due)
    queue._record_response(info, result(2, "", "transient"), job.due)
    assert queue.recovery[ns].successes == 0
    for expected in (2, 3, 4):
        for _ in range(3):
            queue._record_response(info, success, job.due)
            assert queue._capacity(info) == expected - 1
        queue._record_response(info, success, job.due)
        assert queue._capacity(info) == expected
        assert queue._eligible(sibling, job.due)
    assert ns not in queue.recovery
    queue.active.clear()
    queue._backoff(job, limited.model_copy(update={"retry_after": 90}))
    assert queue._capacity(info) == 1 and queue._due(sibling) == 190
    queue.set_remote_capacity(ns, 2)
    for _ in range(8):
        queue._record_response(info, success, 190)
    assert queue._capacity(info) == 2
    queue.revoke_remote_jobs(ns)
    assert ns not in queue.recovery and ns not in queue.cooldown
    asyncio.run(queue.shutdown())


@pytest.mark.parametrize("kind", ["transient", "rate_limited"])
def test_preempted_request_can_be_dispatched_again_on_return(tmp_path, kind):
    writer = PdfWriter()
    for _ in range(8):
        text_page(writer, [line(48, 710, "A new page.")])
    source = tmp_path / "jump.pdf"
    writer.write(source)
    started, release = Event(), Event()

    def respond(_, page, attempt):
        if page == 1 and attempt == 1:
            started.set()
            assert release.wait(5)
            return result(page, "", kind)
        return result(page, "A new page.")

    replay = Replay(respond, network_pool=True)

    async def run():
        root = tmp_path / "store"
        app = create_app(root, resolve_engine=replay.resolve, retry_delay=0.001)
        scheduler = app.state.scheduler
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client, source)
            ns = replay.info.namespace
            key = did, ns, 1
            engine = root / did / "engines" / ns

            async def move(page):
                response = await client.post(
                    f"/api/docs/{did}/cursor",
                    headers=ORIGIN,
                    json={"chapter_slug": "full", "page": page, "client_id": "tab"},
                )
                response.raise_for_status()

            await move(1)
            await eventually(started.is_set)
            await move(8)
            assert not scheduler.active[key, 0].owners
            release.set()
            await eventually(lambda: (key, 0) not in scheduler.active)
            assert ns in scheduler.cooldown
            assert key not in scheduler.status and key not in scheduler.pending
            assert replay.calls[1] == 1
            assert not (engine / "raw/p0001.json").exists()
            assert not (engine / "slices/p0001.json").exists()
            await move(1)
            await eventually((engine / "slices/p0001.json").is_file)
            assert replay.calls[1] == 2 and key not in scheduler.status

    try:
        asyncio.run(run())
    finally:
        release.set()


@pytest.mark.parametrize("kind", ["transient", "rate_limited"])
@pytest.mark.parametrize("seconds,expected", [(90, 90), (300, 300), (9999999999, 300)])
def test_retry_after_is_bounded_for_the_whole_engine(
    tmp_path, monkeypatch, kind, seconds, expected
):
    from readweb.pipeline import scheduler

    replay = Replay(network_pool=True, concurrency=2)
    queue = scheduler.CursorScheduler(tmp_path, replay.resolve)
    monkeypatch.setattr(scheduler, "monotonic", lambda: 100.0)
    meta = DocumentMeta.model_construct(doc_id="a")
    job = scheduler.Job(
        tmp_path, meta, replay.resolve(tmp_path), 1, 0, pinned=(0, 0, 0)
    )
    sibling = scheduler.Job(tmp_path, meta, replay.resolve(tmp_path), 2, 0)
    queue._backoff(job, result(1, "", kind).model_copy(update={"retry_after": seconds}))
    assert queue.pending[job.key] is job
    assert job.due == queue._due(sibling) == 100 + expected
    assert not queue._eligible(sibling, job.due - 0.01)
    assert queue._eligible(sibling, job.due)
    asyncio.run(queue.shutdown())
