import asyncio
import os
import re
import shutil
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import time

import httpx
import pytest
from bs4 import BeautifulSoup
from conftest import FIXTURES
from fastapi.testclient import TestClient
from phase2_replay import Replay, result
from pypdf import PdfWriter
from pypdf.generic import Fit
from test_phase1_integrity import line, text_page
from test_phase2_workbench import ORIGIN, Feed, eventually, metadata, upload

from readweb.adapters.pdf import http_guard, links, textlayer
from readweb.adapters.pdf.adapter import PDF_GATE, probe
from readweb.adapters.pdf.plugins import oxr
from readweb.app import engines
from readweb.app.web import create_app
from readweb.core.config import load_config
from readweb.core.models import Chapter
from readweb.core.store import Store, write_model


def client_for(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://localhost"
    )


def slots(html):
    article = BeautifulSoup(html, "html5lib").article
    return ",".join(node["data-slot"] for node in article.select("section[data-slot]"))


@pytest.mark.parametrize("failure", ["three_transients", "exception"])
def test_forced_failure_releases_only_its_staged_generation_and_restores_stitching(
    tmp_path, failure
):
    release = Event()

    def respond(_, n, attempt):
        if n == 1 and attempt > 1:
            assert release.wait(5)
            if failure == "exception":
                raise RuntimeError("synthetic engine failure")
            return result(n, "", "transient")
        return result(n, "An ex-" if n == 1 else "ample ends.")

    replay = Replay(respond, network_pool=True, concurrency=2)

    async def run():
        app = create_app(tmp_path, resolve_engine=replay.resolve, retry_delay=0.01)
        scheduler = app.state.scheduler
        async with app.router.lifespan_context(app), client_for(app) as client:
            did = await upload(client)
            base = f"/api/docs/{did}"
            path = tmp_path / did / "engines" / replay.info.namespace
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
            url = f"/read/{did}/full"
            cold = BeautifulSoup((await client.get(url)).text, "html5lib").article
            assert cold.p.get_text() == "An example ends."
            before = {p: p.read_bytes() for p in path.glob("*/*.json")}
            res = await client.post(
                base + "/reparse",
                headers=ORIGIN,
                json={"chapter_slug": "full", "page": 1},
            )
            assert res.json()["render_gen"] == 2
            staged = slots((await client.get(url)).text)
            assert "p0001:full" in staged and "p0001:full" != slots(str(cold))
            feed = Feed(
                app, base + "/chapters/full/events", {"gen": 2, "slots": staged}
            )
            await feed.next("status")
            release.set()
            await feed.next(
                "status", lambda v: v["pages"].get("1") == "transient_failed"
            )
            unlock = await feed.next("unlock")
            assert unlock["batches"][0]["replace_slots"] == staged.split(",")
            assert (
                "An ex<a " in unlock["batches"][0]["html"]
                and "ample ends." in unlock["batches"][0]["html"]
            )
            actual = BeautifulSoup((await client.get(url)).text, "html5lib").article
            assert actual.p == cold.p and not slots(str(actual))
            assert (did, replay.info.namespace, 1) not in scheduler.blocked
            assert before == {p: p.read_bytes() for p in path.glob("*/*.json")}
            assert replay.calls[1] == (4 if failure == "three_transients" else 2)
            await feed.close()

    try:
        asyncio.run(run())
    finally:
        release.set()


def settings_body(**overrides):
    return {
        "enabled": True,
        "base_url": "https://engine.example/v1",
        "api_key": "test-key",
        "acknowledge_privacy": True,
        "max_concurrency": 1,
        **overrides,
    }


def test_settings_noop_and_capacity_keep_pins_and_invalidate_only_changed_maps(
    tmp_path, monkeypatch
):
    async def run():
        waiting = asyncio.Event()

        async def hold(*_args):
            await waiting.wait()
            raise AssertionError(
                "Expected the obsolete configuration to cancel the request"
            )

        monkeypatch.setattr(oxr.OxrParser, "parse_async", hold)
        app = create_app(tmp_path)
        scheduler = app.state.scheduler
        async with app.router.lifespan_context(app), client_for(app) as client:
            settings = "/api/settings"
            body = settings_body()
            first = (await client.post(settings, headers=ORIGIN, json=body)).json()
            pinned_doc = await upload(client)
            default_doc = await upload(client, FIXTURES / "rotated.pdf")
            pinned_path = tmp_path / pinned_doc
            info = oxr.OxrParser(body["base_url"]).info
            write_model(pinned_path / "engines" / info.namespace / "info.json", info)
            Store.activate(pinned_path, info.namespace)
            base = f"/api/docs/{pinned_doc}"
            feed = Feed(
                app,
                base + "/chapters/full/events",
                {"gen": 1, "slots": "p0001:full,p0002:full"},
            )
            await feed.next("status")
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
                lambda: len(scheduler.active) == len(scheduler.pending) == 1
            )
            for capacity, background in ((1, False), (1, False), (2, False), (2, True)):
                res = await client.post(
                    settings,
                    headers=ORIGIN,
                    json={
                        **body,
                        "max_concurrency": capacity,
                        "allow_background_p2": background,
                    },
                )
                assert res.status_code == 200
                assert (
                    res.json()["privacy_acknowledged_at"]
                    == first["privacy_acknowledged_at"]
                )
                assert res.json()["revoked_pinned_jobs"] == 0
                assert (
                    Store.read_state(pinned_path).render_gen
                    == Store.read_state(tmp_path / default_doc).render_gen
                    == 1
                )
                jobs = [*scheduler.pending.values(), *scheduler.active.values()]
                assert len(jobs) == 2 and all(j.pinned for j in jobs)
            await eventually(lambda: len(scheduler.active) == 2)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(feed.next("invalidate"), 0.04)
            del body["api_key"]
            moved = await client.post(
                settings,
                headers=ORIGIN,
                json={**body, "base_url": "https://other.example/v1"},
            )
            assert moved.status_code == 200 and moved.json()["revoked_pinned_jobs"] == 2
            assert (
                load_config(tmp_path).oxr.api_key is None
                and load_config(tmp_path).oxr.privacy_acknowledged_at is None
            )
            assert Store.read_state(pinned_path).render_gen == 1
            assert Store.read_state(tmp_path / default_doc).render_gen == 2
            await feed.next(
                "status", lambda v: v["pages"].get("1") == "engine_settings_changed"
            )
            await feed.close()

    asyncio.run(run())


@pytest.mark.parametrize("denial", [401, 402, 403, 200])
def test_oxr_account_error_never_persists_and_credentials_recover_held_neighbor(
    tmp_path, monkeypatch, denial
):
    real_client = httpx.AsyncClient
    calls = []
    mode = "first"

    def respond(request):
        calls.append(mode)
        if mode == "denied":
            if denial == 200:
                return httpx.Response(
                    200, json={"code": 40001, "msg": "quota exceeded"}
                )
            return httpx.Response(denial)
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "result": {
                        "outputs": {
                            "json": {
                                "pages": [
                                    {
                                        "page_size": {"w": 100, "h": 100},
                                        "blocks": [
                                            {
                                                "type": "Text",
                                                "bbox": [20, 30, 65, 45],
                                                "content": "An ex-"
                                                if mode == "first"
                                                else "ample ends.",
                                            }
                                        ],
                                    }
                                ]
                            }
                        }
                    }
                },
            },
        )

    def mock_client(**kwargs):
        assert kwargs["trust_env"] is False
        return real_client(transport=httpx.MockTransport(respond), **kwargs)

    async def run():
        nonlocal mode
        monkeypatch.setattr(httpx, "AsyncClient", mock_client)
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            real_client(
                transport=httpx.ASGITransport(app),
                base_url="http://localhost",
            ) as client,
        ):
            cfg = settings_body()
            (
                await client.post("/api/settings", headers=ORIGIN, json=cfg)
            ).raise_for_status()
            did = await upload(client)
            base = f"/api/docs/{did}"
            namespace = oxr.OxrParser(cfg["base_url"]).info.namespace
            path = tmp_path / did / "engines" / namespace

            async def parse(n):
                (
                    await client.post(
                        base + "/reparse",
                        headers=ORIGIN,
                        json={
                            "chapter_slug": "full",
                            "page": n,
                        },
                    )
                ).raise_for_status()

            await parse(1)
            await eventually((path / "slices/p0001.json").exists)
            ready_before = slots((await client.get(f"/read/{did}/full")).text)
            assert ready_before == "p0001:hold,p0002:full"
            feed = Feed(
                app, base + "/chapters/full/events", {"gen": 1, "slots": ready_before}
            )
            await feed.next("status")
            mode = "denied"
            await parse(2)
            status = await feed.next(
                "status", lambda v: v["pages"].get("2") == "engine_config_error"
            )
            assert "检查设置" in status["engine_error"]
            assert (
                not (path / "raw/p0002.json").exists()
                and not (path / "slices/p0002.json").exists()
            )
            assert (await client.get(f"/read/{did}/full")).text.count("data-slot=") == 2
            assert calls == ["first", "denied"]
            assert app.state.scheduler.engine_config_errors[namespace] > 0
            mode = "recovery"
            (
                await client.post(
                    "/api/settings", headers=ORIGIN, json={**cfg, "api_key": "new-key"}
                )
            ).raise_for_status()
            await parse(2)
            unlock = await feed.next("unlock")
            assert (
                "An ex<a " in unlock["batches"][0]["html"]
                and "ample ends." in unlock["batches"][0]["html"]
            )
            assert (path / "raw/p0002.json").exists() and load_config(
                tmp_path
            ).oxr.api_key == "new-key"
            await feed.close()

    asyncio.run(run())


def multichapter_pdf(tmp_path):
    writer = PdfWriter()
    for n in range(45):
        words = "This chapter contains natural English prose for reliable language detection."
        text_page(writer, [line(48, 710, words if n < 27 else "7 x y 9")])
    writer.add_outline_item(
        title="Chapter One", page_number=0, fit=Fit.xyz(0, 612, None)
    )
    writer.add_outline_item(
        title="Chapter Two", page_number=27, fit=Fit.xyz(0, 400, None)
    )
    pdf = tmp_path / "chapters.pdf"
    writer.write(pdf)
    return pdf


def test_first_render_language_matches_index_and_short_chapter_inherits_majority(
    tmp_path, monkeypatch
):
    source = multichapter_pdf(tmp_path)
    finish_index = Event()
    original = textlayer.build

    def delayed(path, meta, should_stop):
        assert finish_index.wait(5)
        return original(path, meta, should_stop)

    monkeypatch.setattr(textlayer, "build", delayed)

    async def run():
        root = tmp_path / "store"
        app = create_app(root)
        async with app.router.lifespan_context(app), client_for(app) as client:
            did = await upload(client, source)
            meta = metadata(root, did)
            assert len(meta.chapters) == 2
            assert not (root / did / "textlayer.json").exists()

            async def langs():
                return [
                    BeautifulSoup(
                        (await client.get(f"/read/{did}/{chapter.slug}")).text,
                        "html5lib",
                    ).html.get("lang")
                    for chapter in meta.chapters
                ]

            assert await langs() == ["en", "en"]
            finish_index.set()
            await eventually(lambda: did not in app.state.scheduler.builds)
            assert await langs() == ["en", "en"]
            assert (
                textlayer.load(root / did).chapter_languages == meta.chapter_languages
            )

    try:
        asyncio.run(run())
    finally:
        finish_index.set()


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::a9fe:a9fe",
        "::127.0.0.1",
        "::ffff:127.0.0.1",
        "2002:7f00:1::",
        "2001:0000:0808:0808:0000:ffff:80ff:fffe",
    ],
)
def test_private_endpoint_rejects_transition_addresses(address, monkeypatch):
    monkeypatch.setattr(
        http_guard.socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(0, 0, 0, "", (address, 443))],
    )
    with pytest.raises(ValueError):
        http_guard.resolve_public_url("https://engine.example/v1", private=True)


def test_actual_private_parse_rechecks_resolution_before_rasterizing(monkeypatch):
    def never(*_args):
        pytest.fail("The unsafe address must be rejected before rasterizing")

    monkeypatch.setattr(oxr, "image", never)
    monkeypatch.setattr(
        http_guard.socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(0, 0, 0, "", ("127.0.0.1", 443))],
    )
    parser = oxr.OxrParser(
        "https://rebound.example/v1",
        resolve_target=lambda base: http_guard.resolve_public_url(base, private=True),
    )
    sl = asyncio.run(parser.parse_async(FIXTURES / "flow.pdf", 1))
    assert sl.error_kind == "config"


def test_bookmark_scan_yields_and_keeps_duplicate_titles_with_distinct_destinations(
    tmp_path, monkeypatch
):
    writer = PdfWriter()
    for _ in range(3):
        text_page(writer)
    for page in (1, 2):
        writer.add_outline_item(
            title="Repeated", page_number=page, fit=Fit.xyz(0, 450, None)
        )
    source = tmp_path / "bookmarks.pdf"
    writer.write(source)
    meta = probe(source, "a" * 64, "book")
    meta.chapters = [
        Chapter(
            slug=f"ch{n}",
            kind="chapter",
            title="Repeated",
            start_heading="Repeated",
            start_page=n,
            end_page=min(3, n + 1),
        )
        for n in (1, 2, 3)
    ]
    acquired = []
    acquire = PDF_GATE.acquire

    @contextmanager
    def track(*, interactive=True):
        with acquire(interactive=interactive):
            acquired.append(interactive)
            yield

    monkeypatch.setattr(PDF_GATE, "acquire", track)
    monkeypatch.setattr(PDF_GATE, "should_yield", lambda _: True)
    found = links.bookmark_locations(source, meta, {})
    assert found == {
        "ch2": pytest.approx(342 / 792, abs=0.0001),
        "ch3": pytest.approx(342 / 792, abs=0.0001),
    }
    assert len(acquired) == 5 and not any(acquired)


def test_shared_page_resume_uses_the_saved_chapter_without_using_envelope_offset_as_y(
    tmp_path,
):
    source = multichapter_pdf(tmp_path)

    async def run():
        root = tmp_path / "store"
        app = create_app(root)
        async with app.router.lifespan_context(app), client_for(app) as client:
            did = await upload(client, source)
            first, second = metadata(root, did).chapters
            p = second.start_page
            assert first.end_page == p
            (
                await client.post(
                    f"/api/docs/{did}/progress",
                    headers=ORIGIN,
                    json={
                        "chapter_slug": first.slug,
                        "page": p,
                        "page_offset": 0.91,
                        "updated_at": datetime.now(UTC).isoformat(),
                    },
                )
            ).raise_for_status()
            toc = (await client.get(f"/read/{did}")).text
            assert f'href="/read/{did}/{first.slug}#page-{p}"' in toc
            assert "?y=0.910" not in toc

    asyncio.run(run())


def test_event_stream_probe_status_is_read_only_and_handles_terminal_errors(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as client:
        did = client.post(
            "/api/docs",
            headers=ORIGIN | {"Content-Type": "application/pdf"},
            content=(FIXTURES / "flow.pdf").read_bytes(),
        ).json()["doc_id"]
        url = f"/api/docs/{did}/chapters/full/events"
        assert client.head(url).status_code == 204
        assert (
            client.head(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code
            == 403
        )
        assert client.head(url.replace("full", "missing")).status_code == 404
        assert not app.state.scheduler.watchers and not app.state.scheduler.pending


def test_event_stream_browser_module_uses_bounded_backoff_and_terminal_head():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    subprocess.run(
        [
            node,
            "--input-type=module",
            "-e",
            """
        import assert from 'node:assert/strict';
        import {reconnectDelay, terminalEventStreamStatus} from './src/readweb/renderer/static/reader_connection.mjs';
        assert.deepEqual(Array.from({length: 7}, (_, n) => reconnectDelay(n)),
            [650,1300,2600,5200,10000,10000,10000]);
        for (const status of [401,403,404,204,503]) {
          assert.equal(await terminalEventStreamStatus('/events', async (url, opts) => {
            assert.equal(url, '/events');
            assert.equal(opts.method, 'HEAD');
            assert.equal(opts.cache, 'no-store');
            return {status};
          }), status >= 401 && status <= 404 ? status : null);
        }
    """,
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        timeout=10,
    )


def test_unavailable_engines_hidden_and_explicit_reparse_rejected(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(engines, "find_spec", lambda _: None)
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as client:
        did = client.post(
            "/api/docs",
            headers=ORIGIN | {"Content-Type": "application/pdf"},
            content=(FIXTURES / "flow.pdf").read_bytes(),
        ).json()["doc_id"]
        page = client.get(f"/read/{did}/full")
        assert (
            'value="docling-std"' not in page.text
            and 'value="oxr-api"' not in page.text
        )
        request = client.post(
            f"/api/docs/{did}/reparse",
            headers=ORIGIN,
            json={
                "chapter_slug": "full",
                "engine": "docling-std",
                "action": "switch",
                "page": 1,
            },
        )
        assert request.status_code == 409 and "引擎不可用" in request.json()["detail"]
        assert Store.read_state(tmp_path / did).page_overrides == {}


def test_startup_sweep_removes_trash_and_only_stale_uploads(tmp_path):
    trash = tmp_path / ".trash-0123456789ab"
    trash.mkdir()
    (trash / "source.pdf").touch()
    uploads = tmp_path / ".uploads"
    uploads.mkdir()
    stale, fresh = uploads / "stale.pdf", uploads / "fresh.pdf"
    stale.touch()
    fresh.touch()
    os.utime(stale, (time() - 172800, time() - 172800))
    with TestClient(create_app(tmp_path), base_url="http://localhost") as client:
        assert client.get("/").status_code == 200
        assert not trash.exists() and not stale.exists() and fresh.exists()


def test_container_build_omits_uv_cache_and_excludes_secret_and_pdf_context():
    root = Path(__file__).resolve().parents[1]
    assert "uv sync --no-cache --frozen --no-dev" in (root / "Dockerfile").read_text()
    assert {"**/.env*", "**/*.pdf"} <= set(
        (root / ".dockerignore").read_text().splitlines()
    )


def test_v2_closeout_records_completed_tasks_and_external_limits():
    docs = Path(__file__).resolve().parents[1] / "docs"
    plan = (docs / "v2-plan.md").read_text()
    acceptance = (docs / "spikes/v2-acceptance.md").read_text()
    design = (docs / "design.md").read_text()

    def status(document):
        title, banner, *_ = (
            line.strip() for line in document.splitlines() if line.strip()
        )
        assert title.startswith("# ")
        assert banner.startswith("> **状态**：")
        return banner.removeprefix("> **状态**：").strip()

    assert status(design).startswith("生效中")
    completed = re.findall(r"^- \[x\] \*\*Task (\d+)\b", plan, re.MULTILINE)
    assert completed == ["1", "2", "3", "4", "5"]
    for document in (plan, acceptance):
        assert status(document).startswith("已完成")
        boundary = re.search(
            r"^#{2,} [^\n]*外部边界[^\n]*\n(.*?)(?=^#{2,} |\Z)",
            document,
            re.MULTILINE | re.DOTALL,
        )
        assert boundary
        details = boundary.group(1)
        for topic in (
            "OXR",
            "TTFR",
            "429",
            "沉浸式翻译",
            "Chrome",
            "Translation Timeout",
        ):
            assert topic in details
