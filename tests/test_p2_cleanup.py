import asyncio
import socket
import sys
from threading import Event
from time import monotonic

import httpx
import pypdfium2 as pdf
import pytest
from conftest import FIXTURES
from fastapi.testclient import TestClient
from phase2_replay import Replay, result
from pypdf import PdfWriter
from test_phase2_workbench import ORIGIN, eventually, upload

from readweb.adapters.pdf.textlayer import probe_with_languages
from readweb.app import cli
from readweb.app.web import create_app
from readweb.core.config import AppConfig, OxrEngineConfig
from readweb.core.store import Store, load_ready_slice, write_model
from readweb.pipeline import normalize


@pytest.mark.parametrize("recovery", ["commit", "cooldown"])
def test_engine_config_recovery_resumes_cursor_enqueue(tmp_path, recovery):
    started = Event()
    release = Event()

    def respond(_, page, attempt):
        if page == 1 and attempt == 1:
            return result(page, "", "config")
        if page == 2:
            started.set()
            assert release.wait(5)
        return result(page, "The remote account has recovered.")

    replay = Replay(respond, network_pool=True, concurrency=2)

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
            ns = replay.info.namespace
            key = (did, ns, 1)

            async def reparse(page):
                (
                    await client.post(
                        base + "/reparse",
                        headers=ORIGIN,
                        json={"page": page, "chapter_slug": "full"},
                    )
                ).raise_for_status()

            async def cursor():
                (
                    await client.post(
                        base + "/cursor",
                        headers=ORIGIN,
                        json={"page": 1, "chapter_slug": "full", "client_id": "tab"},
                    )
                ).raise_for_status()

            if recovery == "commit":
                await reparse(2)
                await eventually(started.is_set)
            await reparse(1)
            await eventually(lambda: scheduler.status.get(key) == "engine_config_error")
            assert scheduler.engine_config_errors[ns] > monotonic()
            await cursor()
            assert replay.calls[1] == 1 and key not in scheduler.pending

            if recovery == "cooldown":
                scheduler.engine_config_errors[ns] = monotonic() - 1
                scheduler.wakeup.set()
            release.set()
            await eventually(lambda: ns not in scheduler.engine_config_errors)
            assert key not in scheduler.status
            await cursor()
            engine_dir = tmp_path / did / "engines" / ns
            await eventually((engine_dir / "slices" / "p0001.json").is_file)
            assert replay.calls[1] == 2

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_private_save_disabled_oxr_without_dns(tmp_path, monkeypatch):
    monkeypatch.setenv("READWEB_AUTH_TOKEN", "private-token")
    endpoint = "https://engine.example/v1"
    write_model(
        tmp_path / "config.json",
        AppConfig(oxr=OxrEngineConfig(enabled=True, base_url=endpoint)),
    )
    attempted = []

    def offline(host, *_args, **_kwargs):
        attempted.append(host)
        raise socket.gaierror("DNS unavailable")

    monkeypatch.setattr(socket, "getaddrinfo", offline)
    app = create_app(tmp_path, host="0.0.0.0")
    headers = {"Authorization": "Bearer private-token"}
    body = {
        "enabled": False,
        "base_url": endpoint,
        "max_concurrency": 2,
    }
    with TestClient(app, base_url="https://reader.example") as client:
        response = client.post("/api/settings", headers=headers, json=body)
        assert response.status_code == 200 and response.json()["enabled"] is False
        assert attempted == []
        assert (
            client.post(
                "/api/settings", headers=headers, json={**body, "enabled": True}
            ).status_code
            == 422
        )
        assert (
            client.post("/api/settings/test-engine", headers=headers).status_code == 502
        )
        assert attempted == ["engine.example", "engine.example"]


def test_upload_language_sample_caps_all_pdf_page_reads(tmp_path, monkeypatch):
    source = tmp_path / "mostly-blank.pdf"
    writer = PdfWriter()
    for _ in range(1000):
        writer.add_blank_page(width=612, height=792)
    writer.write(source)
    original = pdf.PdfDocument.__getitem__
    reads = []

    def count(document, index):
        reads.append(index)
        return original(document, index)

    monkeypatch.setattr(pdf.PdfDocument, "__getitem__", count)
    meta = probe_with_languages(source, "a" * 64, "Blank")
    assert meta.page_count == 1000
    assert not any(meta.chapter_languages.values())
    assert len(reads) == len(set(reads)) == 24


def test_cursor_disk_scan_keeps_event_loop_available(tmp_path, monkeypatch):
    scan_started = Event()
    release_scan = Event()
    replay = Replay()

    async def run():
        app = create_app(tmp_path, resolve_engine=replay.resolve)
        scheduler = app.state.scheduler
        cache_status = scheduler._cache_status

        def slow_read(*args):
            scan_started.set()
            assert release_scan.wait(5)
            return cache_status(*args)

        monkeypatch.setattr(scheduler, "_cache_status", slow_read)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app), base_url="http://localhost"
            ) as client,
        ):
            did = await upload(client)
            cursor = asyncio.create_task(
                client.post(
                    f"/api/docs/{did}/cursor",
                    headers=ORIGIN,
                    json={"page": 1, "chapter_slug": "full", "client_id": "tab"},
                )
            )
            try:
                await eventually(scan_started.is_set)
                async with asyncio.timeout(2):
                    assert (await client.get("/api/settings")).status_code == 200
                assert not cursor.done()
            finally:
                release_scan.set()
                (await cursor).raise_for_status()

    asyncio.run(run())


def test_cli_overwrite_bumps_render_generation(tmp_path, monkeypatch):
    replay = Replay()
    monkeypatch.setattr(
        cli, "DoclingParser", lambda _name: replay.resolve(tmp_path).factory()
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "readweb",
            "parse",
            str(FIXTURES / "flow.pdf"),
            "--engine",
            "docling-std",
            "--pages",
            "1",
            "--store",
            str(tmp_path),
        ],
    )
    cli.main()
    directory = next(tmp_path.iterdir())
    engine_dir = directory / "engines" / replay.info.namespace
    before = Store.read_state(directory).render_gen
    cli.main()
    assert Store.read_state(directory).render_gen == before

    old = load_ready_slice(engine_dir, 1)
    old.normalizer_version = "old"
    write_model(engine_dir / "slices" / "p0001.json", old)
    cli.main()
    assert Store.read_state(directory).render_gen == before + 1
    assert load_ready_slice(engine_dir, 1).normalizer_version == normalize.VERSION
    assert replay.calls[1] == 1


def test_ipv4_loopback_alias_and_strict_authorities(tmp_path):
    origin = "http://127.12.34.56:8000"
    app = create_app(tmp_path, host="127.12.34.56")
    with TestClient(app, base_url=origin) as client:
        assert client.get("/").status_code == 200
        assert (
            client.post(
                "/api/settings",
                headers={"Origin": origin},
                json={
                    "enabled": False,
                    "base_url": "https://engine.example/v1",
                    "max_concurrency": 2,
                },
            ).status_code
            == 200
        )
        assert (
            client.get("/", headers={"Host": "127.0.0.1.evil.com"}).status_code == 403
        )
        assert (
            client.post(
                "/api/settings",
                headers={"Origin": "http://127.12.34.56.evil.com:8000"},
                json={},
            ).status_code
            == 403
        )


def test_corrupt_private_settings_and_secret_recover(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("READWEB_AUTH_TOKEN", "private-token")
    (tmp_path / "config.json").write_text(
        '{"oxr":{"enabled":true,"max_concurrency":0}}'
    )
    secret = tmp_path / ".session_secret"
    secret.write_text('{"key":"bad-key","session_epoch":1}')
    app = create_app(tmp_path, host="0.0.0.0")
    origin = "https://reader.example"
    with TestClient(app, base_url=origin) as client:
        headers = {"Origin": origin}
        login = {"token": "private-token"}
        assert client.post("/login", json=login, headers=headers).status_code == 200
        settings = client.get("/api/settings")
        assert settings.status_code == 200 and settings.json()["enabled"] is False
        secret.write_bytes(b"{")
        assert client.get("/api/settings").status_code == 401
        assert client.post("/login", json=login, headers=headers).status_code == 200
        assert client.get("/api/settings").status_code == 200
    assert "Invalid .session_secret." in caplog.text
    assert "Using disabled OXR defaults." in caplog.text
