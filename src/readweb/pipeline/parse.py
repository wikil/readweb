from collections.abc import Callable
from functools import partial
from pathlib import Path

from filelock import FileLock

from readweb.adapters.pdf.adapter import crop_page, probe
from readweb.adapters.pdf.plugin_base import EngineInfo, PageResult, PdfParserPlugin
from readweb.adapters.pdf.textlayer import TextLayerIndex, ensure
from readweb.core.models import DocumentMeta, Slice
from readweb.core.store import Store, write_model

from . import normalize as norm


def prepare(store: Store, source: Path, plugin: PdfParserPlugin):
    directory, meta = store.import_pdf(source, probe)
    return directory, meta, activate_engine(directory, plugin.info)


def activate_engine(directory: Path, info: EngineInfo) -> Path:
    engine_dir = directory / "engines" / info.namespace
    write_model(engine_dir / "info.json", info)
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
) -> Slice | None:
    """Rebuild derivatives from raw. Only a CLI caller supplies a recognizer."""
    name = f"p{n:04}.json"
    raw_path = engine_dir / "raw" / name
    slice_path = engine_dir / "slices" / name

    def current():
        if slice_path.exists():
            sl = Slice.model_validate_json(slice_path.read_bytes())
            if sl.normalizer_version == norm.VERSION and not (
                retry and sl.status == "failed"
            ):
                return sl
        return None

    if (sl := current()) is not None:
        return sl
    if recognize is None and not raw_path.exists():
        return None
    with FileLock(engine_dir / f".p{n:04}.lock"):
        if (sl := current()) is not None:
            return sl
        raw = (
            PageResult.model_validate_json(raw_path.read_bytes())
            if raw_path.exists()
            else None
        )
        if raw is None or (retry and raw.status == "failed"):
            if recognize is None:
                return None
            raw = recognize(n)
            if raw.page_num != n:
                raise ValueError("Parser returned a different page")
            write_model(raw_path, raw)
        sl = norm.normalize(
            raw,
            info,
            meta,
            index or ensure(directory),
            directory / "source.pdf",
            partial(crop_page, directory, engine_dir, n),
        )
        write_model(slice_path, sl)
        return sl


def parse(directory, meta, engine_dir, plugin, pages, retry=False):
    index = ensure(directory)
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
                    ),
                    state,
                )
    finally:
        if loaded:
            plugin.close()
