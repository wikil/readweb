import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from threading import Event, Lock, Thread
from weakref import WeakValueDictionary

from filelock import FileLock

from readweb.adapters.pdf.adapter import crop_page
from readweb.adapters.pdf.links import LinkIndex
from readweb.adapters.pdf.links import ensure as ensure_links
from readweb.adapters.pdf.plugin_base import EngineInfo, PageResult, PdfParserPlugin
from readweb.adapters.pdf.textlayer import (
    TextLayerIndex,
    ensure,
    probe_with_languages,
    record_ocr_language,
)
from readweb.core.models import NONTERMINAL_ERRORS, DocumentMeta, DocumentState, Slice
from readweb.core.store import Store, load_ready_slice, write_model

from . import normalize as norm


@dataclass
class IndexBuild:
    ready: Event = field(default_factory=Event)
    cancelled: Event = field(default_factory=Event)
    result: tuple[TextLayerIndex, LinkIndex] | None = None
    error: Exception | None = None
    _listeners: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(
        default_factory=list
    )
    _listeners_lock: Lock = field(default_factory=Lock)

    def wait(self) -> tuple[TextLayerIndex, LinkIndex]:
        self.ready.wait()
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result

    async def wait_async(self) -> tuple[TextLayerIndex, LinkIndex]:
        subscription = asyncio.get_running_loop(), asyncio.Event()
        with self._listeners_lock:
            if self.ready.is_set():
                return self.wait()
            self._listeners.append(subscription)
        try:
            await subscription[1].wait()
            return self.wait()
        finally:
            with self._listeners_lock:
                if subscription in self._listeners:
                    self._listeners.remove(subscription)

    def finish(self) -> None:
        with self._listeners_lock:
            self.ready.set()
            for loop, event in self._listeners:
                if not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(event.set)
                    except RuntimeError:
                        pass
            self._listeners.clear()


_index_builds: dict[Path, IndexBuild] = {}
_index_builds_lock = Lock()
_cli_pages = WeakValueDictionary()
_cli_guard = Lock()


def current_index_build(directory: Path) -> IndexBuild | None:
    with _index_builds_lock:
        return _index_builds.get(directory.resolve())


def start_indexes(directory: Path, meta: DocumentMeta) -> IndexBuild:
    directory = directory.resolve()
    with _index_builds_lock:
        if running := _index_builds.get(directory):
            return running
        build = _index_builds[directory] = IndexBuild()

    def run():
        try:
            stop = build.cancelled.is_set
            build.result = (
                ensure(directory, meta, stop),
                ensure_links(directory, meta, stop),
            )
        except Exception as exc:
            build.error = exc
        finally:
            with _index_builds_lock:
                build.finish()
                del _index_builds[directory]

    Thread(target=run, name=f"readweb-index-{meta.doc_id}", daemon=True).start()
    return build


def import_pdf(store: Store, source: Path):
    directory, meta = store.import_pdf(source, probe_with_languages)
    start_indexes(directory, meta)
    return directory, meta


def prepare(store: Store, source: Path, plugin: PdfParserPlugin):
    directory, meta = import_pdf(store, source)
    return directory, meta, activate_engine(directory, plugin.info)


def activate_engine(
    directory: Path, info: EngineInfo, *, invalidate: bool = False
) -> Path:
    engine_dir = directory / "engines" / info.namespace
    write_model(engine_dir / "info.json", info)
    if invalidate:

        def activate(state):
            if state.active_engine != info.namespace:
                state.active_engine = info.namespace
                state.render_gen += 1

        Store.update_state(directory, activate)
    else:
        Store.activate(directory, info.namespace)
    return engine_dir


def resolve_slice(
    directory: Path,
    meta: DocumentMeta,
    engine_dir: Path,
    info: EngineInfo,
    index: TextLayerIndex | None,
    n: int,
    recognize: Callable[[int], PageResult] | None = None,
    retry: bool = False,
    links: LinkIndex | None = None,
) -> Slice | None:
    """Rebuild derivatives from raw or explicit CLI recognition outside the HTTP path."""
    name = f"p{n:04}.json"
    raw_path = engine_dir / "raw" / name
    slice_path = engine_dir / "slices" / name

    def current():
        sl = load_ready_slice(engine_dir, n)
        if (
            sl
            and sl.normalizer_version == norm.VERSION
            and not (retry and sl.status == "failed")
        ):
            return sl
        return None

    if (sl := current()) is not None:
        return sl
    if recognize is None and not raw_path.exists():
        return None
    if index is None or links is None:
        ready_index, ready_links = start_indexes(directory, meta).wait()
        index = ready_index if index is None else index
        links = ready_links if links is None else links
    with _cli_guard:
        mutex = _cli_pages.setdefault(slice_path.resolve(), Lock())
    with mutex:
        if (sl := current()) is not None:
            return sl
        raw = (
            PageResult.model_validate_json(raw_path.read_bytes())
            if raw_path.exists()
            else None
        )
        recognized = raw is None or (retry and raw.status == "failed")
        if recognized:
            if recognize is None:
                return None
            raw = recognize(n)
            if raw.page_num != n:
                raise ValueError("Parser returned a different page")
        sl = norm.normalize(
            raw,
            info,
            meta,
            index,
            directory / "source.pdf",
            partial(crop_page, directory, engine_dir, n),
            links,
        )
        if sl.error_kind not in NONTERMINAL_ERRORS:

            def publish(state: DocumentState) -> None:
                nonlocal sl
                with FileLock(engine_dir / f".p{n:04}.lock"):
                    if (winner := current()) is not None:
                        sl = winner
                        return
                    overwrites_slice = slice_path.exists()
                    if recognized:
                        write_model(raw_path, raw)
                    write_model(slice_path, sl)
                    if overwrites_slice:
                        state.render_gen += 1

            Store.update_state(directory, publish)
    if info.supports_ocr and sl.status == "ok":
        record_ocr_language(directory, meta, index, sl)
    return sl


def parse(directory, meta, engine_dir, plugin, pages, retry=False):
    index, links = start_indexes(directory, meta).wait()
    loaded = False

    def recognize(n):
        nonlocal loaded
        if not loaded:
            plugin.load()
            loaded = True
        return plugin.parse_page(directory / "source.pdf", n)

    try:
        for n in pages:
            state = index.states[n - 1]
            if state == "none" and not plugin.info.supports_ocr:
                yield n, None, state
            else:
                yield (
                    n,
                    resolve_slice(
                        directory,
                        meta,
                        engine_dir,
                        plugin.info,
                        index,
                        n,
                        recognize,
                        retry,
                        links,
                    ),
                    state,
                )
    finally:
        if loaded:
            plugin.close()
