"""Regression tests for the UI/UX redesign backend (Phases 1-2)."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from threading import Event

import httpx
import pytest
from conftest import FIXTURES
from fastapi.testclient import TestClient
from phase2_replay import result
from pypdf import PdfWriter
from pypdf.generic import Fit
from test_phase1_integrity import line, text_page
from test_phase2_workbench import ORIGIN, Feed, eventually, upload

from readweb.adapters.pdf.plugins.deepseek_ocr import DeepSeekOcrParser
from readweb.adapters.pdf.plugins.oxr import OxrParser
from readweb.app.engines import EngineRegistry
from readweb.app.web import create_app
from readweb.core.config import load_config
from readweb.core.store import Store, load_ready_slice

URL = "/api/settings"
OX = "oxr-api"
DS = "deepseek-ocr"


def _enable_oxr(client, **extra):
    return client.post(
        URL,
        json={
            "provider": OX,
            "enabled": True,
            "acknowledge_privacy": True,
            **extra,
        },
    )


def _enable_ds(client, **extra):
    return client.post(
        URL,
        json={
            "provider": DS,
            "enabled": True,
            "api_key": "synthetic-key",
            "acknowledge_privacy": True,
            **extra,
        },
    )


def _make_pdf(path, pages=10, *, multichapter=False):
    writer = PdfWriter()
    for n in range(pages):
        text_page(writer, [line(48, 710, f"Synthetic page {n + 1} with natural prose.")])
    if multichapter and pages >= 6:
        writer.add_outline_item(
            title="Chapter One", page_number=0, fit=Fit.xyz(0, 612, None)
        )
        writer.add_outline_item(
            title="Chapter Two", page_number=pages // 2, fit=Fit.xyz(0, 400, None)
        )
    writer.write(path)
    return path


def test_bug1_fixed_doc_engine_switch_preserves_parsed_pages(tmp_path, monkeypatch):
    async def run():
        async def fake_parse(self, path, n):
            return result(n, f"Parsed by {self.info.name} p{n}")

        monkeypatch.setattr(OxrParser, "parse_async", fake_parse)
        monkeypatch.setattr(DeepSeekOcrParser, "parse_async", fake_parse)
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://localhost",
                headers=ORIGIN,
            ) as client,
        ):
            assert (await _enable_oxr(client)).status_code == 200
            doc = await upload(client)
            ox_ns = OxrParser().info.namespace
            ds_ns = DeepSeekOcrParser().info.namespace

            # Parse page 1 under OXR and simulate normal cursor state (active_engine=ox_ns, no override).
            await client.post(
                f"/api/docs/{doc}/reparse",
                json={"chapter_slug": "full", "page": 1, "action": "retry"},
            )
            await eventually(
                lambda: load_ready_slice(tmp_path / doc / "engines" / ox_ns, 1)
                is not None
            )
            Store.update_state(
                tmp_path / doc,
                lambda st: st.model_copy(
                    update={"active_engine": ox_ns, "page_overrides": {}}
                ),
            )

            # Switch default to DeepSeek and disable OXR.
            res = await _enable_ds(client, default_engine=DS)
            assert res.status_code == 200
            assert res.json()["doc_engine_summary"]["mismatched"] == 1
            assert doc in res.json()["doc_engine_summary"]["doc_ids"]
            assert (
                await client.post(URL, json={"provider": OX, "enabled": False})
            ).status_code == 200

            from bs4 import BeautifulSoup

            html = (await client.get(f"/read/{doc}/full")).text
            slot_ids = ",".join(
                el["data-slot"]
                for el in BeautifulSoup(html, "html5lib").select(
                    "article section[data-slot]"
                )
            )
            gen_before = Store.read_state(tmp_path / doc).render_gen
            feed = Feed(
                app,
                f"/api/docs/{doc}/chapters/full/events",
                {"gen": gen_before, "slots": slot_ids},
            )
            stuck = await feed.next("status")
            assert stuck["engine_enabled"] is False

            # Switch book's engine to DeepSeek via POST /api/docs/{doc_id}/engine.
            sw = await client.post(f"/api/docs/{doc}/engine", json={"engine": DS})
            assert sw.status_code == 200
            body = sw.json()
            assert body["changed"] is True
            assert body["active_engine"] == ds_ns
            assert body["preserved_pages"] == 1

            # Already-parsed page 1 stays on OXR namespace without bumping render_gen.
            state = Store.read_state(tmp_path / doc)
            assert state.active_engine == ds_ns
            assert state.page_overrides[1] == ox_ns
            assert state.namespace_for(2) == ds_ns
            assert state.render_gen == gen_before

            # SSE immediately reports engine_enabled=True for the unparsed page.
            recovered = await feed.next(
                "status", lambda s: s["engine_enabled"] is True
            )
            assert recovered["doc_engine"] == DS
            await feed.close()

            # Page 2 can now be parsed using DeepSeek.
            rep = await client.post(
                f"/api/docs/{doc}/reparse",
                json={"chapter_slug": "full", "page": 2, "action": "retry"},
            )
            assert rep.status_code == 200
            await eventually(
                lambda: load_ready_slice(tmp_path / doc / "engines" / ds_ns, 2)
                is not None
            )

    asyncio.run(run())


def test_batch_migrate_doc_engines(tmp_path, monkeypatch):
    async def run():
        async def fake_parse(self, path, n):
            return result(n, f"Parsed by {self.info.name}")

        monkeypatch.setattr(OxrParser, "parse_async", fake_parse)
        monkeypatch.setattr(DeepSeekOcrParser, "parse_async", fake_parse)
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://localhost",
                headers=ORIGIN,
            ) as client,
        ):
            await _enable_oxr(client)
            await _enable_ds(client, default_engine=DS)
            d1 = await upload(client, FIXTURES / "flow.pdf")
            d2 = await upload(client, FIXTURES / "rotated.pdf")
            ox_ns = OxrParser().info.namespace
            ds_ns = DeepSeekOcrParser().info.namespace
            Store.update_state(
                tmp_path / d1, lambda st: setattr(st, "active_engine", ox_ns)
            )
            Store.update_state(
                tmp_path / d2, lambda st: setattr(st, "active_engine", ox_ns)
            )
            mig = await client.post("/api/docs/engine/migrate", json={})
            assert mig.status_code == 200
            assert mig.json()["count"] == 2
            assert Store.read_state(tmp_path / d1).active_engine == ds_ns
            assert Store.read_state(tmp_path / d2).active_engine == ds_ns

    asyncio.run(run())


def test_bug2_fixed_reparse_limit_retry_and_same_engine_switch(tmp_path, monkeypatch):
    pdf = _make_pdf(tmp_path / "ten.pdf", pages=10)

    async def run():
        async def fake_parse(self, path, n):
            return result(n, f"Parsed by {self.info.name}")

        monkeypatch.setattr(OxrParser, "parse_async", fake_parse)
        monkeypatch.setattr(DeepSeekOcrParser, "parse_async", fake_parse)
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://localhost",
                headers=ORIGIN,
            ) as client,
        ):
            assert (await _enable_oxr(client)).status_code == 200
            assert (await _enable_ds(client)).status_code == 200
            doc = await upload(client, pdf)
            ox_ns = OxrParser().info.namespace
            ds_ns = DeepSeekOcrParser().info.namespace

            # Parse page 1 successfully under OXR.
            resp = await client.post(
                f"/api/docs/{doc}/reparse",
                json={"chapter_slug": "full", "page": 1, "action": "retry"},
            )
            assert resp.status_code == 200
            await eventually(
                lambda: load_ready_slice(tmp_path / doc / "engines" / ox_ns, 1)
                is not None
            )

            # Fix 2a: action="retry", page=None, engine=DS skips ok page 1 BEFORE touching page_overrides.
            resp = await client.post(
                f"/api/docs/{doc}/reparse",
                json={"chapter_slug": "full", "engine": DS, "action": "retry"},
            )
            assert resp.status_code == 200
            state = Store.read_state(tmp_path / doc)
            assert state.page_overrides.get(1) != ds_ns
            assert state.page_overrides.get(2) == ds_ns

            # Wait briefly so pending/active tasks settle cleanly before next switch.
            await eventually(lambda: not app.state.scheduler.active)

            # Fix 2b: same-engine switch on already-DS pages returns queued=0, reload=False.
            same = await client.post(
                f"/api/docs/{doc}/reparse",
                json={
                    "chapter_slug": "full",
                    "engine": DS,
                    "action": "switch",
                    "page": 2,
                },
            )
            assert same.status_code == 200
            assert same.json()["queued"] == 0 and same.json()["reload"] is False

            # Fix 2c: action="switch", page=None, limit=3 honors limit.
            resp = await client.post(
                f"/api/docs/{doc}/reparse",
                json={
                    "chapter_slug": "full",
                    "engine": OX,
                    "action": "switch",
                    "limit": 3,
                },
            )
            assert resp.status_code == 200
            assert resp.json()["queued"] == 3

    asyncio.run(run())


def test_bug3_fixed_enabling_first_engine_no_invalidate_on_empty_chapter(tmp_path):
    async def run():
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://localhost",
                headers=ORIGIN,
            ) as client,
        ):
            doc = await upload(client, FIXTURES / "flow.pdf")
            feed = Feed(
                app,
                f"/api/docs/{doc}/chapters/full/events",
                {"gen": 1, "slots": "p0001:full,p0002:full"},
            )
            initial = await feed.next("status")
            assert initial["engine_enabled"] is False
            assert (await _enable_oxr(client)).status_code == 200
            updated = await feed.next(
                "status", lambda s: s["engine_enabled"] is True
            )
            assert updated["doc_engine"] == OX
            assert Store.read_state(tmp_path / doc).render_gen == 1
            await feed.close()

    asyncio.run(run())


def test_provider_metadata_states_and_auto_default(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost", headers=ORIGIN) as client:
        data = client.get(URL).json()
        assert [p["id"] for p in data["providers"]] == [OX, DS]
        oxr, ds = data["providers"]
        assert oxr["price_label"] == "免费"
        assert oxr["price_per_1k_pages"] is None
        assert "改进模型" in oxr["data_use"]
        assert oxr["state"] == "disabled"
        assert ds["price_label"] == "每千页 ¥1.5"
        assert ds["price_per_1k_pages"] == 1.5
        assert ds["key_url"]
        assert data["engine_status"]["state"] == "disabled"
        assert data["engine_status"]["short_label"] == "开启识别服务"
        assert oxr["label"] == "免费云端识别 (OXR)"

        # Enable DS without specifying default_engine -> auto-set because none available.
        saved = client.post(
            URL,
            json={
                "provider": DS,
                "enabled": True,
                "api_key": "synthetic",
                "acknowledge_privacy": True,
            },
        ).json()
        assert saved["default_engine"] == DS
        assert saved["engine_status"]["state"] == "default"
        assert saved["engine_status"]["id"] == DS
        assert saved["engine_status"]["short_label"] == "识别服务：DeepSeek"
        provs = {p["id"]: p for p in saved["providers"]}
        assert provs[DS]["state"] == "default"
        assert provs[OX]["state"] == "disabled"

        # Enable OXR -> becomes ready (DS stays default); switch default to OXR -> 识别服务：免费版.
        saved2 = client.post(
            URL,
            json={"provider": OX, "enabled": True, "acknowledge_privacy": True},
        ).json()
        assert saved2["default_engine"] == DS
        provs2 = {p["id"]: p for p in saved2["providers"]}
        assert provs2[OX]["state"] == "ready"
        saved_ox = client.post(URL, json={"default_engine": OX}).json()
        assert saved_ox["engine_status"]["short_label"] == "识别服务：免费版"
        client.post(URL, json={"default_engine": DS})

        # Simulate active config error on DS namespace.
        ds_ns = DeepSeekOcrParser().info.namespace
        app.state.scheduler.engine_config_errors[ds_ns] = 9999999999.0
        err_view = client.get(URL).json()
        assert {p["id"]: p["state"] for p in err_view["providers"]}[DS] == "error"
        assert err_view["engine_status"]["state"] == "error"
        assert err_view["engine_status"]["short_label"] == "识别服务异常"

        # Partial config (enabled without key) -> needs_setup.
        reg = EngineRegistry(tmp_path)
        assert reg.describe(load_config(tmp_path))["providers"][1]["state"] == "default"
        client.post(URL, json={"provider": DS, "api_key": ""})
        needs = client.get(URL).json()
        assert {p["id"]: p["state"] for p in needs["providers"]}[DS] == "needs_setup"


@pytest.mark.parametrize(
    "status_code,expected_reason",
    [
        (401, "auth_invalid"),
        (403, "auth_invalid"),
        (402, "insufficient_balance"),
        (429, "rate_limited"),
        (503, "network_error"),
        (400, "invalid_response"),
    ],
)
def test_test_engine_structured_reasons(
    tmp_path, monkeypatch, status_code, expected_reason
):
    real_client = httpx.Client

    def mock_client(**kwargs):
        return real_client(
            **kwargs,
            transport=httpx.MockTransport(lambda req: httpx.Response(status_code)),
        )

    monkeypatch.setattr(httpx, "Client", mock_client)
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost", headers=ORIGIN) as client:
        client.post(
            URL,
            json={
                "provider": DS,
                "enabled": True,
                "api_key": "synthetic",
                "acknowledge_privacy": True,
            },
        )
        res = client.post(URL + "/test-engine", json={"provider": DS})
        assert res.status_code == 200
        payload = res.json()
        assert payload["ok"] is False
        assert payload["reason"] == expected_reason
        assert payload["message"]


def test_test_engine_network_error_and_ok(tmp_path, monkeypatch):
    real_client = httpx.Client
    fail_net = True

    def respond(req):
        if fail_net:
            raise httpx.ConnectTimeout("timeout")
        return httpx.Response(200, json={"code": 0})

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: real_client(**kw, transport=httpx.MockTransport(respond)),
    )
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost", headers=ORIGIN) as client:
        client.post(
            URL, json={"provider": OX, "enabled": True, "acknowledge_privacy": True}
        )
        bad = client.post(URL + "/test-engine", json={"provider": OX}).json()
        assert bad["ok"] is False and bad["reason"] == "network_error"
        fail_net = False
        good = client.post(URL + "/test-engine", json={"provider": OX}).json()
        assert good == {"ok": True, "reason": "ok", "message": "连接成功"}


def test_sse_reports_queued_and_parsing_statuses(tmp_path, monkeypatch):
    started = Event()
    release = Event()

    async def slow_parse(self, path, n):
        started.set()
        await asyncio.to_thread(release.wait, 5)
        return result(n, f"Done {n}")

    monkeypatch.setattr(OxrParser, "parse_async", slow_parse)

    async def run():
        app = create_app(tmp_path)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://localhost",
                headers=ORIGIN,
            ) as client,
        ):
            await _enable_oxr(client, max_concurrency=1)
            doc = await upload(client, FIXTURES / "flow.pdf")
            feed = Feed(
                app,
                f"/api/docs/{doc}/chapters/full/events",
                {"gen": 1, "slots": "p0001:full,p0002:full"},
            )
            await feed.next("status")
            await client.post(
                f"/api/docs/{doc}/reparse",
                json={"chapter_slug": "full", "action": "remaining", "limit": 2},
            )
            await eventually(started.is_set)
            st = await feed.next(
                "status",
                lambda s: s["pages"].get("1") == "parsing"
                and s["pages"].get("2") == "queued",
            )
            assert st["pages"]["1"] == "parsing"
            assert st["pages"]["2"] == "queued"
            release.set()
            await feed.close()

    try:
        asyncio.run(run())
    finally:
        release.set()


def test_library_sorting_single_chapter_redirect_and_template_contexts(tmp_path):
    single_pdf = _make_pdf(tmp_path / "single.pdf", pages=2, multichapter=False)
    multi_pdf = _make_pdf(tmp_path / "multi.pdf", pages=45, multichapter=True)
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost", headers=ORIGIN) as client:
        r1 = client.post(
            "/api/docs",
            headers={
                **ORIGIN,
                "Content-Type": "application/pdf",
                "X-Filename": "single.pdf",
            },
            content=single_pdf.read_bytes(),
        ).json()
        r2 = client.post(
            "/api/docs",
            headers={
                **ORIGIN,
                "Content-Type": "application/pdf",
                "X-Filename": "multi.pdf",
            },
            content=multi_pdf.read_bytes(),
        ).json()
        assert r1["single_chapter"] is True and r1["url"].endswith("/full")
        assert r2["single_chapter"] is False and r2["url"] == f"/read/{r2['doc_id']}"

        # Single-chapter GET /read/{doc_id} returns 302 redirect.
        redir = client.get(f"/read/{r1['doc_id']}", follow_redirects=False)
        assert redir.status_code == 302
        assert redir.headers["location"].startswith(f"/read/{r1['doc_id']}/")

        # Multi-chapter GET /read/{doc_id} renders 200 contents page.
        contents = client.get(f"/read/{r2['doc_id']}", follow_redirects=False)
        assert contents.status_code == 200

        # Set older mtime on r1, newer progress on r1 -> r1 should sort before r2.
        now = datetime.now(UTC)
        os.utime(tmp_path / r1["doc_id"] / "meta.json", (1000, 1000))
        os.utime(tmp_path / r2["doc_id"] / "meta.json", (2000, 2000))
        client.post(
            f"/api/docs/{r1['doc_id']}/progress",
            json={
                "chapter_slug": "full",
                "page": 1,
                "page_offset": 0.5,
                "updated_at": (now + timedelta(minutes=5)).isoformat(),
            },
        )
        shelf = client.get("/")
        assert shelf.status_code == 200
        assert shelf.text.index(">single<") < shelf.text.index(">multi<")
        assert "继续阅读" in shelf.text

        # Importing a brand-new unstarted book with newer mtime must NOT hide the spotlight.
        newer_pdf = _make_pdf(tmp_path / "newest.pdf", pages=2, multichapter=False)
        r3 = client.post(
            "/api/docs",
            headers={
                **ORIGIN,
                "Content-Type": "application/pdf",
                "X-Filename": "newest.pdf",
            },
            content=newer_pdf.read_bytes(),
        ).json()
        os.utime(tmp_path / r3["doc_id"] / "meta.json", (now.timestamp() + 3600, now.timestamp() + 3600))
        shelf2 = client.get("/")
        assert shelf2.status_code == 200
        assert "spotlight-card" in shelf2.text
        spotlight_slice = shelf2.text.split('class="spotlight-card"', 1)[1].split(
            "</section>", 1
        )[0]
        assert ">single<" in spotlight_slice
        assert ">newest<" not in spotlight_slice
