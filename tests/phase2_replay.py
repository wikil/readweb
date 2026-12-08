"""Synthetic-only parser controls for scheduler and offline reader checks."""

from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic, sleep

from readweb.adapters.pdf.plugin_base import BasePdfParser
from readweb.core.models import EngineInfo, PageResult, RawBlock, RawLabel, TextRun
from readweb.pipeline.scheduler import EngineSpec


def result(n, text, error=None):
    return PageResult(
        page_num=n,
        status="failed" if error else "ok",
        error_kind=error,
        elapsed_ms=0,
        requested_at=datetime.now(UTC),
        blocks=[]
        if error
        else [
            RawBlock(
                label=RawLabel.TEXT,
                bbox=(0.16, 0.27, 0.77, 0.43),
                runs=[TextRun(text=text)],
            ),
        ],
    )


class Replay:
    def __init__(self, handler=None, *, network_pool=False, concurrency=1, delay=0):
        self.info = EngineInfo(
            name="replay",
            version="1",
            compat_version="1",
            config_hash="1234abcd",
            supports_ocr=True,
            remote=network_pool,
            max_concurrency=concurrency,
        )
        self.handler = handler
        self.delay = delay
        self.calls = Counter()
        self.timeline = []
        self.lock = Lock()

    def resolve(self, _directory, _namespace=""):
        return EngineSpec(self.info, lambda: ReplayParser(self))


class ReplayParser(BasePdfParser):
    def __init__(self, replay):
        self.replay = replay
        self.info = replay.info

    def parse_page(self, path: Path, page_num: int) -> PageResult:
        with self.replay.lock:
            self.replay.calls[page_num] += 1
            attempt = self.replay.calls[page_num]
            self.replay.timeline.append((page_num, attempt, monotonic()))
        if self.replay.delay:
            sleep(self.replay.delay)
        if self.replay.handler:
            return self.replay.handler(path, page_num, attempt)
        return result(
            page_num, "This synthetic paragraph verifies progressive reading."
        )
