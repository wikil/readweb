"""Docling recognition in a reusable process with a hard per-page deadline."""

import platform
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from time import monotonic

from readweb.core.inline import split_math
from readweb.core.models import MathRun, TextRun
from readweb.core.models import RawLabel as L

from ..plugin_base import (
    BasePdfParser,
    EngineInfo,
    EngineUnavailable,
    PageResult,
    RawBlock,
)

MLX = platform.system() == "Darwin" and platform.machine() == "arm64"
MODEL = "ibm-granite/granite-docling-258M" + ("-mlx" if MLX else "")
REVISION = (
    "e9939db25d2f296c8678d0491c4609a8c596c50a"
    if MLX
    else "cfc93c2fafd4b19bc7ea2f4206d4579d0ab9de6a"
)
LABELS = {label.value: label for label in L} | {
    "paragraph": L.TEXT,
    "chart": L.PICTURE,
    "checkbox_selected": L.LIST_ITEM,
    "checkbox_unselected": L.LIST_ITEM,
}


def converter(mode):
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        OcrMacOptions,
        PdfPipelineOptions,
        VlmConvertOptions,
        VlmPipelineOptions,
    )
    from docling.datamodel.vlm_engine_options import (
        MlxVlmEngineOptions,
        TransformersVlmEngineOptions,
    )
    from docling.document_converter import (
        DocumentConverter,
        ImageFormatOption,
        PdfFormatOption,
    )
    from docling.pipeline.vlm_pipeline import VlmPipeline

    if mode == "docling-vlm":
        cfg = VlmConvertOptions.from_preset(
            "granite_docling",
            engine_options=MlxVlmEngineOptions()
            if MLX
            else TransformersVlmEngineOptions(),
        )
        cfg.model_spec = cfg.model_spec.model_copy(deep=True)
        cfg.model_spec.revision = REVISION
        opts = dict(
            pipeline_cls=VlmPipeline,
            pipeline_options=VlmPipelineOptions(vlm_options=cfg),
        )
    else:
        opts = dict(
            pipeline_options=PdfPipelineOptions(
                do_formula_enrichment=True,
                **({"ocr_options": OcrMacOptions()} if MLX else {}),
            )
        )
    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(**opts),
            InputFormat.IMAGE: ImageFormatOption(**opts),
        }
    )


def extract(doc):
    from docling_core.types.doc import ContentLayer

    blocks = []
    inline_groups = {}
    for item, depth in doc.iterate_items(included_content_layers=set(ContentLayer)):
        if not getattr(item, "prov", None):
            # No reliable localization: force a visible full-page fallback.
            if getattr(item, "text", ""):
                blocks.append(RawBlock(label=L.UNKNOWN, bbox=(0, 0, 1, 1)))
            continue
        prov = item.prov[0]
        size = doc.pages[prov.page_no].size
        box = prov.bbox.to_top_left_origin(size.height)
        bbox = (
            max(0, box.l / size.width),
            max(0, box.t / size.height),
            min(1, box.r / size.width),
            min(1, box.b / size.height),
        )
        if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
            blocks.append(RawBlock(label=L.UNKNOWN, bbox=(0, 0, 1, 1)))
            continue
        label = LABELS.get(item.label.value, L.UNKNOWN)
        value = getattr(item, "text", "") or ""
        parent = item.parent.resolve(doc) if item.parent else None
        if parent and parent.label.value == "inline":
            if parent.self_ref not in inline_groups:
                inline_groups[parent.self_ref] = RawBlock(label=L.TEXT, bbox=bbox)
                blocks.append(inline_groups[parent.self_ref])
            block = inline_groups[parent.self_ref]
            x, y, r, b = block.bbox
            block.bbox = (
                min(x, bbox[0]),
                min(y, bbox[1]),
                max(r, bbox[2]),
                max(b, bbox[3]),
            )
            if block.runs and value and not value.startswith((".", ",", ";", ":")):
                block.runs.append(TextRun(text=" "))
            block.runs.append(
                MathRun(latex=value) if label == L.FORMULA else TextRun(text=value)
            )
        else:
            blocks.append(
                RawBlock(
                    label=label,
                    bbox=bbox,
                    runs=split_math(value) if value else [],
                    level_hint=getattr(item, "level", None),
                    list_level=max(0, depth - 2) if label == L.LIST_ITEM else None,
                    latex=value if label == L.FORMULA else None,
                    code_text=value if label == L.CODE else None,
                    table_html=item.export_to_html(doc=doc)
                    if label == L.TABLE
                    else None,
                )
            )
    return blocks


def recognize(engine, path, n):
    import pypdfium2 as pdf
    from docling.datamodel.base_models import DocumentStream

    from ..adapter import PDF_GATE, image

    with (
        PDF_GATE.acquire(),
        closing(pdf.PdfDocument(path)) as doc,
        closing(doc[n - 1]) as page,
    ):
        rasterize = (
            page.get_rotation() != 0
            or page.get_cropbox() != page.get_mediabox()
            or page.get_mediabox()[:2] != (0, 0)
        )
    if rasterize:
        # Supply the exact visible canvas to avoid mixing Docling MediaBox coordinates with cropped reader images.
        stream = BytesIO()
        image(path, n).save(stream, "PNG")
        stream.seek(0)
        res = engine.convert(DocumentStream(name="page.png", stream=stream))
    else:
        res = engine.convert(path, page_range=(n, n))
    if res.status.value != "success":
        raise ValueError(f"Docling conversion: {res.status.value}")
    return extract(res.document)


def worker(pipe, mode):
    try:
        engine = converter(mode)
        while True:
            request = pipe.recv()
            if request is None:
                break
            try:
                blocks = recognize(engine, *request)
                pipe.send((blocks, None))
            except Exception as exc:
                pipe.send(([], f"{type(exc).__name__}: {exc}"))
    except (EOFError, BrokenPipeError):
        pass
    finally:
        pipe.close()


class DoclingParser(BasePdfParser):
    def __init__(self, mode):
        try:
            release = version("docling")
        except PackageNotFoundError:
            release = "2.156.0"
        config = (
            f"{mode}|{MODEL}@{REVISION}"
            if mode == "docling-vlm"
            else f"{mode}|formula=True|ocr={'mac' if MLX else 'auto'}|preset={release.split('.')[1]}"
        )
        self.info = EngineInfo(
            name=mode,
            version=release,
            compat_version=release.split(".")[0],
            config_hash=sha256((config + "|adapter1").encode()).hexdigest(),
            supports_ocr=True,
        )
        self.process = None

    def load(self):
        try:
            version("docling")
        except PackageNotFoundError as exc:
            raise EngineUnavailable(
                "请使用 uv run --extra local readweb parse 安装本地引擎"
            ) from exc
        ctx = get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.process = ctx.Process(
            target=worker, args=(child, self.info.name), daemon=True
        )
        self.process.start()
        child.close()

    def close(self):
        if self.process:
            self.process.terminate()
            self.process.join(timeout=2)
            if self.process.is_alive():
                self.process.kill()
                self.process.join()
            self.pipe.close()
            self.process = None

    def parse_page(self, pdf_path: Path, page_num: int) -> PageResult:
        now = datetime.now(UTC)
        t = monotonic()
        error_kind = None
        try:
            if self.process is None:
                self.load()
            self.pipe.send((pdf_path, page_num))
            if not self.pipe.poll(180):
                raise TimeoutError("Docling exceeded 180 seconds")
            blocks, error = self.pipe.recv()
            if error:
                error_kind = "fatal"
        except (TimeoutError, EOFError, BrokenPipeError, OSError) as exc:
            self.close()
            blocks, error = [], f"{type(exc).__name__}: {exc}"
            error_kind = "transient"
        provenance = {"engine_version": self.info.version}
        if self.info.name == "docling-vlm":
            provenance.update(model=MODEL, revision=REVISION)
        return PageResult(
            page_num=page_num,
            status="failed" if error else "ok",
            blocks=blocks,
            error=error,
            error_kind=error_kind,
            elapsed_ms=int((monotonic() - t) * 1000),
            requested_at=now,
            provenance=provenance,
        )
