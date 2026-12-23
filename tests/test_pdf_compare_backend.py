import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier, Event
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter

from readweb.adapters.pdf import adapter
from readweb.app.web import create_app
from readweb.core.store import Store


@pytest.fixture
def book(tmp_path):
    source = tmp_path / "tiers.pdf"
    writer = PdfWriter()
    for height in (300, 1250, 2500):
        writer.add_blank_page(width=200, height=height)
    writer.write(source)
    directory, meta = Store(tmp_path).import_pdf(source, adapter.probe)
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost") as client:
        yield client, directory, app.state.scheduler, f"/assets/{meta.doc_id}/pages"


@pytest.mark.parametrize("query", ["tier=invalid", "r=0"])
def test_invalid_page_query(book, query):
    client, _, _, pages = book
    assert client.get(f"{pages}/1?{query}").status_code == 422


@pytest.mark.parametrize(
    ("page", "sizes"),
    [
        (1, [(400, 600), (520, 780), (700, 1050)]),
        (2, [(400, 2500), (520, 3250), (640, 4000)]),
        (3, [(320, 4000)] * 3),
    ],
)
def test_page_tiers_and_size_cap(book, page, sizes):
    client, directory, _, pages = book
    url = f"{pages}/{page}"
    cached = directory / "pages" / f"p{page:04}.webp"
    standard = client.get(url).content
    assert cached.read_bytes() == standard
    for tier, size in zip(("std", "med", "hq"), sizes, strict=True):
        response = client.get(f"{url}?tier={tier}&r=1")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/webp"
        assert (
            response.headers["cache-control"] == "private, max-age=31536000, immutable"
        )
        with Image.open(BytesIO(response.content)) as decoded:
            assert decoded.format == "WEBP"
            assert decoded.size == size
        if tier == "std":
            assert response.content == standard
    assert list(cached.parent.iterdir()) == [cached]
    assert cached.read_bytes() == standard


@pytest.mark.parametrize("tier", ["med", "hq"])
def test_detail_pages_are_never_cached_on_server(book, monkeypatch, tier):
    client, directory, _, pages = book
    render = Mock(wraps=adapter.image)
    monkeypatch.setattr(adapter, "image", render)
    for _ in range(2):
        assert client.get(f"{pages}/1?tier={tier}&r=1").status_code == 200
    assert render.call_count == 2
    assert not (directory / "pages").exists()


@pytest.mark.parametrize("tier", ["med", "hq"])
def test_tombstoned_page_never_renders(book, monkeypatch, tier):
    client, directory, scheduler, pages = book
    scheduler.tombstones.add(directory.name)
    render = Mock()
    monkeypatch.setattr(adapter, "image", render)
    assert client.get(f"{pages}/1?tier={tier}").status_code == 404
    render.assert_not_called()
    assert not (directory / "pages").exists()


def test_hq_saturation_leaves_standard_render_available(book, monkeypatch):
    client, _, _, pages = book
    image = adapter.image
    occupied = Barrier(3, timeout=5)
    release = Event()

    def hold_hq(path, page, scale=2):
        # Hold both workers outside the shared PDFium gate.
        if scale == 3.5:
            occupied.wait()
            assert release.wait(10)
        elif scale == 2.6:
            assert release.is_set(), "med bypassed the saturated HQ limiter"
        return image(path, page, scale)

    monkeypatch.setattr(adapter, "image", hold_hq)
    with ThreadPoolExecutor(max_workers=4) as pool:
        hq = [pool.submit(client.get, f"{pages}/1?tier=hq") for _ in range(2)]
        try:
            occupied.wait()
            med = pool.submit(client.get, f"{pages}/1?tier=med")
            std = pool.submit(client.get, f"{pages}/1?tier=std")
            assert std.result(timeout=5).status_code == 200
            assert not med.done()
        finally:
            release.set()
        assert all(task.result().status_code == 200 for task in [*hq, med])


@pytest.mark.parametrize("abort", ["disconnect", "tombstone", "missing_meta"])
def test_abort_after_image_skips_encoding(book, monkeypatch, abort):
    client, directory, scheduler, pages = book
    image = adapter.image
    rendered = Event()

    def render(*args):
        original = image(*args)
        if abort == "tombstone":
            scheduler.tombstones.add(directory.name)
        elif abort == "missing_meta":
            (directory / "meta.json").unlink()
        rendered.set()
        return original

    async def disconnected(request):
        return abort == "disconnect" and rendered.is_set()

    save = Mock()
    monkeypatch.setattr(adapter, "image", render)
    monkeypatch.setattr(Request, "is_disconnected", disconnected)
    monkeypatch.setattr(Image.Image, "save", save)
    response = client.get(f"{pages}/1?tier=hq")
    assert response.status_code == (499 if abort == "disconnect" else 404)
    assert rendered.is_set()
    save.assert_not_called()
    assert not (directory / "pages").exists()


def test_standard_page_skips_render_after_middleware_disconnect(book, monkeypatch):
    client, _, _, pages = book

    async def consumed_disconnect(request):
        request.scope["readweb.asset_disconnected"] = True
        return False

    render = Mock()
    monkeypatch.setattr(Request, "is_disconnected", consumed_disconnect)
    monkeypatch.setattr(adapter, "image", render)
    assert client.get(f"{pages}/1").status_code == 499
    render.assert_not_called()


def test_asgi_disconnect_reaches_page_through_security_middleware(book, monkeypatch):
    client, _, _, pages = book
    rendered = Event()
    image = adapter.image

    def render(*args):
        original = image(*args)
        rendered.set()
        return original

    async def receive():
        if rendered.is_set():
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b""}

    save = Mock()
    monkeypatch.setattr(adapter, "image", render)
    monkeypatch.setattr(Image.Image, "save", save)
    scope = {
        "type": "http",
        "method": "GET",
        "path": f"{pages}/1",
        "headers": [(b"host", b"localhost")],
        "query_string": b"tier=med",
    }
    send = AsyncMock()
    asyncio.run(client.app(scope, receive, send))
    assert rendered.is_set()
    assert send.await_args_list[0].args[0]["status"] == 499
    save.assert_not_called()


def test_deletion_during_encoding_discards_response(book, monkeypatch):
    client, directory, scheduler, pages = book
    save = Image.Image.save

    def encode(*args, **kwargs):
        save(*args, **kwargs)
        scheduler.tombstones.add(directory.name)

    monkeypatch.setattr(Image.Image, "save", encode)
    assert client.get(f"{pages}/1?tier=med").status_code == 404
    assert not (directory / "pages").exists()
