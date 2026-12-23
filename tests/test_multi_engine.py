"""Offline checks for remote configuration, privacy and dispatch isolation."""

import asyncio
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from conftest import FIXTURES
from fastapi.testclient import TestClient
from phase2_replay import result
from test_phase2_workbench import ORIGIN, eventually, upload

from readweb.adapters.pdf.http_guard import resolve_public_url
from readweb.adapters.pdf.plugins.deepseek_ocr import DeepSeekOcrParser
from readweb.adapters.pdf.plugins.oxr import OxrParser
from readweb.app import cli
from readweb.app.engines import PROVIDERS, EngineRegistry
from readweb.app.web import create_app
from readweb.core.config import load_config
from readweb.core.models import PageResult
from readweb.core.store import Store, load_ready_slice
from readweb.pipeline.parse import import_pdf
from readweb.pipeline.scheduler import CursorScheduler, EngineSpec

DS = "deepseek-ocr"
OX = "oxr-api"
URL = "/api/settings"


def test_migration_and_origin_isolation(tmp_path):
    old = {
        "base_url": "https://oxr.example/api",
        "enabled": True,
        "api_key": "synthetic-legacy",
        "privacy_acknowledged_at": "2026-01-01T00:00:00Z",
        "allow_background_p2": True,
        "max_concurrency": 3,
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"oxr": old}))
    legacy = load_config(tmp_path).remotes[OX]
    assert legacy.model_dump(mode="json", exclude={"options"}) == old
    assert "remotes" not in json.loads(path.read_bytes())
    with TestClient(
        create_app(tmp_path), base_url="http://localhost", headers=ORIGIN
    ) as client:
        view = client.get(URL).json()
        assert view["default_engine"] == OX and "synthetic" not in json.dumps(view)
        providers = {p["id"]: p for p in view["providers"]}
        assert (
            providers[DS]["requires_api_key"]
            and providers[DS]["settings"]["max_concurrency"] == 4
        )
        assert "¥0.0015" in providers[DS]["test_notice"]
        assert client.post(URL, json={"default_engine": OX}).status_code == 200
        updated = json.loads(path.read_bytes())
        assert (
            updated["schema_version"] == 2
            and "oxr" not in updated
            and path.stat().st_mode & 0o777 == 0o600
        )
        assert load_config(tmp_path).remotes[OX] == legacy
        registry = EngineRegistry(tmp_path)
        assert (
            client.post(
                URL, json=dict(provider=DS, enabled=True, acknowledge_privacy=True)
            ).status_code
            == 200
        )
        assert registry.resolve(tmp_path, DS) is None
        assert (
            client.post(URL + "/test-engine", json={"provider": DS}).status_code == 422
        )
        saved = client.post(
            URL,
            json=dict(
                provider=DS,
                api_key="synthetic-other",
                max_concurrency=12,
                default_engine=DS,
            ),
        )
        assert saved.status_code == 200 and "synthetic" not in saved.text
        assert registry.resolve(tmp_path).info.max_concurrency == 12
        assert {DS, OX} <= dict(registry.available(tmp_path)).keys()
        assert client.post(
            URL, json=dict(provider=DS, base_url="https://api.deepseek.com:443/other")
        ).is_success
        assert registry.resolve(tmp_path, DS) is not None
        assert client.post(
            URL,
            json=dict(
                provider=DS,
                base_url="https://new.example/api",
                acknowledge_privacy=True,
            ),
        ).is_success
        cfg = load_config(tmp_path)
        assert cfg.remotes[OX] == legacy
        assert (
            not cfg.remotes[DS].api_key and not cfg.remotes[DS].privacy_acknowledged_at
        )
        assert registry.resolve(tmp_path) is None


def test_provider_validation_and_test_dispatch(tmp_path, monkeypatch):
    probes = []

    def probe(self):
        probes.append(self.info.name)
        return True, "ok"

    for plugin in (DeepSeekOcrParser, OxrParser):
        monkeypatch.setattr(plugin, "test_connection", probe)
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost", headers=ORIGIN) as client:
        for provider, limit in ((DS, 12), (OX, 4)):
            for n in (0, limit + 1):
                assert (
                    client.post(
                        URL, json=dict(provider=provider, max_concurrency=n)
                    ).status_code
                    == 422
                )
            assert client.post(
                URL,
                json=dict(
                    provider=provider, max_concurrency=limit, api_key="synthetic"
                ),
            ).is_success
            ns = (
                PROVIDERS[provider]
                .build(PROVIDERS[provider].defaults(), None)
                .info.namespace
            )
            assert app.state.scheduler.remote_capacity[ns] == limit
        for bad in (
            {"provider": "other"},
            {"default_engine": "other"},
            {"base_url": "file:///bad"},
            {"api_key": ["synthetic"]},
        ):
            resp = client.post(URL, json=bad)
            assert resp.status_code == 422 and "synthetic" not in resp.text
        assert client.post(URL, json={"default_engine": DS}).is_success
        assert client.post(URL + "/test-engine").json()["ok"]
        assert client.post(URL + "/test-engine", json={"provider": OX}).json()["ok"]
        assert (
            client.post(URL + "/test-engine", json={"provider": "other"}).status_code
            == 422
        )
        assert probes == [DS, OX]


def test_public_full_url_pin_and_rebinding(monkeypatch):
    url = "https://models.example:8443/path/ocr?format=json"
    ips = ["2606:4700:4700::1111"]
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [(0, 0, 0, "", (ip, 8443)) for ip in ips],
    )
    assert resolve_public_url(url, private=True) == (
        "https://[2606:4700:4700::1111]:8443/path/ocr?format=json",
        {"Host": "models.example:8443"},
        {"sni_hostname": "models.example"},
    )
    ips.append("8.8.8.8")
    assert (
        resolve_public_url(url, private=True)[0]
        == "https://8.8.8.8:8443/path/ocr?format=json"
    )
    ips.append("10.0.0.1")
    assert resolve_public_url(url, private=False) == (url, {}, {})
    for invalid in (url, "ftp://models.example/file", "https://a@models.example"):
        with pytest.raises(ValueError):
            resolve_public_url(invalid, private=True)
    plugin = DeepSeekOcrParser(
        api_key="synthetic",
        resolve_target=EngineRegistry(Path("."), private=True).resolver,
    )
    assert asyncio.run(plugin.parse_async(Path("unused"), 1)).error_kind == "config"


def test_cli_deepseek_missing_key_and_override(monkeypatch, capsys):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["readweb", "parse", "unused", "--engine", DS])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2 and "DEEPSEEK_API_KEY" in capsys.readouterr().err
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic")
    monkeypatch.setenv("READWEB_DEEPSEEK_BASE_URL", "https://custom.example")
    assert (
        PROVIDERS[DS].cli_plugin().info.namespace
        == DeepSeekOcrParser("https://custom.example").info.namespace
    )


def test_billable_async_request_commits_after_last_cursor_leaves(tmp_path):
    directory, meta = import_pdf(Store(tmp_path), FIXTURES / "flow.pdf")

    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()
        seen = []

        async def parse(path, n):
            seen.append(n)
            started.set()
            await finish.wait()
            return result(n, "A synthetic paid result")

        info = DeepSeekOcrParser().info
        spec = EngineSpec(info, DeepSeekOcrParser, async_parse=parse)
        scheduler = CursorScheduler(tmp_path, lambda *_: spec)
        try:
            pages = scheduler.cursor(directory, meta, 1, 1, 2)
            scheduler.apply_cursor(directory, meta, "tab", pages)
            await asyncio.wait_for(started.wait(), 3)
            assert scheduler.pending and len(scheduler.active) == 1
            scheduler.begin_cursor(meta.doc_id, "tab")
            assert (
                not scheduler.pending
                and not next(iter(scheduler.active.values())).owners
            )
            finish.set()
            await eventually(lambda: not scheduler.active)
            engine = directory / "engines" / info.namespace
            assert seen == [1]
            assert (
                PageResult.model_validate_json(
                    (engine / "raw/p0001.json").read_bytes()
                ).status
                == "ok"
            )
            assert load_ready_slice(engine, 1).status == "ok"
            assert not (engine / "raw/p0002.json").exists()
        finally:
            await scheduler.shutdown()

    asyncio.run(run())


def test_switch_and_revoke_are_scoped_to_provider(tmp_path, monkeypatch):
    async def run():
        release = asyncio.Event()
        cancelled = []

        async def wait_for_result(self, path, n):
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.append((self.info.name, n))
                raise
            return result(n, "Cached page from " + self.info.name)

        monkeypatch.setattr(DeepSeekOcrParser, "parse_async", wait_for_result)
        monkeypatch.setattr(OxrParser, "parse_async", wait_for_result)
        app = create_app(tmp_path)
        scheduler = app.state.scheduler
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://localhost",
                headers=ORIGIN,
            ) as client,
        ):
            for provider in (OX, DS):
                response = await client.post(
                    URL,
                    json=dict(
                        provider=provider,
                        enabled=True,
                        acknowledge_privacy=True,
                        api_key="synthetic",
                    ),
                )
                response.raise_for_status()
            doc = await upload(client)
            other = await upload(client, FIXTURES / "rotated.pdf")
            page = await client.get(f"/read/{doc}/full")
            for name in (OX, DS):
                assert f'"id": "{name}"' in page.text

            async def switch(engine, n=None):
                response = await client.post(
                    f"/api/docs/{doc}/reparse",
                    json=dict(
                        action="switch", engine=engine, chapter_slug="full", page=n
                    ),
                )
                response.raise_for_status()

            await switch(DS, 1)
            await switch(OX, 2)
            await eventually(lambda: len(scheduler.active) == 2)
            before = Store.read_state(tmp_path / doc)
            other_gen = Store.read_state(tmp_path / other).render_gen
            change = await client.post(URL, json=dict(default_engine=DS))
            assert change.json()["revoked_pinned_jobs"] == 0
            assert Store.read_state(tmp_path / other).render_gen == other_gen + 1
            assert Store.read_state(tmp_path / doc).render_gen == before.render_gen
            assert before.namespace_for(1).startswith(
                DS + "@"
            ) and before.namespace_for(2).startswith(OX + "@")
            change = await client.post(
                URL, json=dict(provider=OX, api_key="replacement")
            )
            assert change.json()["revoked_pinned_jobs"] == 1
            await eventually(lambda: len(scheduler.active) == 1)
            assert cancelled == [(OX, 2)]
            release.set()
            await eventually(lambda: not scheduler.active)
            ds = tmp_path / doc / "engines" / before.namespace_for(1)
            assert load_ready_slice(ds, 1).status == "ok"
            await switch(DS)
            await eventually(lambda: load_ready_slice(ds, 2))
            state = Store.read_state(tmp_path / doc)
            assert state.namespace_for(1) == state.namespace_for(2) == ds.name
            assert state.render_gen == before.render_gen

    asyncio.run(run())


@pytest.mark.parametrize(
    "address",
    [
        "fec0::1",
        "::ffff:0:127.0.0.1",
        "::ffff:0:8.8.8.8",
        "::",
        "::1",
        "fe80::1",
        "2002:e000:1::",
        "127.0.0.1",
    ],
)
def test_private_deepseek_save_and_probe_recheck_dns(tmp_path, monkeypatch, address):
    monkeypatch.setenv("READWEB_AUTH_TOKEN", "synthetic")
    answers = ["8.8.8.8"]

    def resolve(*args, **kwargs):
        return [(0, 0, 0, "", (ip, 443)) for ip in answers]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    app = create_app(tmp_path, host="0.0.0.0")
    with TestClient(
        app,
        base_url="https://reader.example",
        headers={"Authorization": "Bearer synthetic"},
    ) as client:
        body = dict(
            provider=DS,
            enabled=True,
            base_url="https://ocr.example",
            api_key="synthetic",
            acknowledge_privacy=True,
        )
        assert client.post(URL, json=body).is_success
        answers.append(address)
        assert client.post(URL, json=body).status_code == 422
        assert (
            client.post(URL + "/test-engine", json=dict(provider=DS)).status_code == 422
        )


def test_workbench_new_provider_default():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    subprocess.run(
        [node, Path(__file__).with_name("workbench_settings.mjs")],
        check=True,
        timeout=10,
    )
