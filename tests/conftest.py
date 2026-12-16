from pathlib import Path

import httpx
import pytest
from pydantic import TypeAdapter

from readweb.adapters.pdf.plugin_base import BasePdfParser, EngineInfo, PageResult
from readweb.core.store import Store
from readweb.pipeline.parse import parse, prepare

FIXTURES = Path(__file__).parent / "fixtures"


class FakePlugin(BasePdfParser):
    info = EngineInfo(
        name="fixture", version="1.2.3", compat_version="1", config_hash="aabbccdd"
    )

    def __init__(self):
        self.results = TypeAdapter(list[PageResult]).validate_json(
            (FIXTURES / "raw.json").read_bytes()
        )
        self.calls = []

    def parse_page(self, pdf_path, page_num):
        self.calls.append(page_num)
        return self.results[page_num - 1]


@pytest.fixture
def library(tmp_path):
    plugin = FakePlugin()
    store = Store(tmp_path)
    directory, meta, engine = prepare(store, FIXTURES / "flow.pdf", plugin)
    return store, directory, meta, engine, plugin


@pytest.fixture
def ready(library):
    _, d, m, e, p = library
    list(parse(d, m, e, p, [1, 2]))
    return library


@pytest.fixture(autouse=True)
def offline_http(monkeypatch):
    """Only in-process ASGI and mock transports may handle HTTP in the test suite."""

    def reject(*args, **kwargs):
        pytest.fail("Real HTTP transport attempted during offline tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reject)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject)
