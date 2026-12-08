"""Extract inert link annotations and frozen bookmark locations with PDFium."""

import ctypes as ct
import json
import logging
from contextlib import closing
from math import isfinite
from pathlib import Path
from time import monotonic

import pypdfium2 as pdf
from filelock import FileLock
from pydantic import BaseModel
from pypdfium2 import PdfPosConv
from pypdfium2 import raw as pdfium

from readweb.core.inline import safe_href
from readweb.core.models import BBox, DocumentMeta, PdfLinkTarget
from readweb.core.store import write_model

from .adapter import PDF_GATE, background_pages, check_scan, visible_bbox

VERSION = "1"
logger = logging.getLogger(__name__)


class PdfLink(BaseModel):
    bbox: BBox
    text: str
    before: str = ""
    after: str = ""
    target: PdfLinkTarget | None = None
    uri: str | None = None


class LinkIndex(BaseModel):
    version: str = VERSION
    pages: dict[int, list[PdfLink]] = {}
    bookmark_y: dict[str, float] = {}


def _vertical_map(page):
    conv = PdfPosConv(page, (0, 0, 10000, 10000, 0))
    left, bottom, right, top = page.get_bbox()
    _, origin = conv.to_bitmap(left, bottom)
    _, horizontal = conv.to_bitmap(right, bottom)
    _, vertical = conv.to_bitmap(left, top)
    return (
        left,
        bottom,
        origin,
        (horizontal - origin) / (right - left),
        (vertical - origin) / (top - bottom),
    )


def dest_target(
    doc, dest, maps, current_page=None, current_index=None
) -> PdfLinkTarget | None:
    dest_index = pdfium.FPDFDest_GetDestPageIndex(doc, dest)
    if not 0 <= dest_index < len(doc):
        return None
    target = PdfLinkTarget(page=dest_index + 1)
    has_x, has_y, has_zoom = ct.c_int(), ct.c_int(), ct.c_int()
    x, y, zoom = ct.c_float(), ct.c_float(), ct.c_float()
    if not pdfium.FPDFDest_GetLocationInPage(dest, has_x, has_y, has_zoom, x, y, zoom):
        return target
    if not has_y.value or not isfinite(y.value):
        return target

    if dest_index not in maps:
        if current_page is not None and current_index == dest_index:
            maps[dest_index] = _vertical_map(current_page)
        else:
            with closing(doc[dest_index]) as page:
                maps[dest_index] = _vertical_map(page)
    left, bottom, origin, x_factor, y_factor = maps[dest_index]
    px = x.value if has_x.value and isfinite(x.value) else left
    py = origin + (px - left) * x_factor + (y.value - bottom) * y_factor
    target.y = max(0, min(1, py / 10000))
    return target


def link_rects(link):
    rects = []
    quad = pdfium.FS_QUADPOINTSF()
    for i in range(pdfium.FPDFLink_CountQuadPoints(link)):
        if pdfium.FPDFLink_GetQuadPoints(link, i, quad):
            xs = (quad.x1, quad.x2, quad.x3, quad.x4)
            ys = (quad.y1, quad.y2, quad.y3, quad.y4)
            if min(xs) < max(xs) and min(ys) < max(ys):
                rects.append((min(xs), min(ys), max(xs), max(ys)))
    if rects:
        return rects
    rect = pdfium.FS_RECTF()
    if pdfium.FPDFLink_GetAnnotRect(link, rect):
        return [(rect.left, rect.bottom, rect.right, rect.top)]
    return []


def extract_page(doc, page, index, maps):
    offset, handle = ct.c_int(), pdfium.FPDF_LINK()
    found = []
    while pdfium.FPDFLink_Enumerate(page, offset, ct.byref(handle)):
        action = pdfium.FPDFLink_GetAction(handle)
        kind = pdfium.FPDFAction_GetType(action) if action else None
        if kind not in {None, pdfium.PDFACTION_GOTO, pdfium.PDFACTION_URI}:
            continue
        dest = pdfium.FPDFLink_GetDest(doc, handle)
        uri = None
        if not dest and action:
            if kind == pdfium.PDFACTION_GOTO:
                dest = pdfium.FPDFAction_GetDest(doc, action)
            elif kind == pdfium.PDFACTION_URI:
                size = pdfium.FPDFAction_GetURIPath(doc, action, None, 0)
                if 0 < size <= 8192:
                    buffer = ct.create_string_buffer(size)
                    pdfium.FPDFAction_GetURIPath(doc, action, buffer, size)
                    uri = safe_href(buffer.value.decode("utf-8", errors="replace"))
        target = dest_target(doc, dest, maps, page, index) if dest else None
        if not (target or uri):
            continue
        rects = link_rects(handle)
        if not rects:
            continue
        union = (
            min(r[0] for r in rects),
            min(r[1] for r in rects),
            max(r[2] for r in rects),
            max(r[3] for r in rects),
        )
        box = visible_bbox(page, union)
        if box[0] < box[2] and box[1] < box[3]:
            ordered = sorted(
                rects,
                key=lambda r: (visible_bbox(page, r)[1], visible_bbox(page, r)[0]),
            )
            found.append((box, ordered, target, uri))
    if not found:
        return []
    links = []
    with closing(page.get_textpage()) as layer:
        for box, rects, target, uri in found:
            text = " ".join(layer.get_text_bounded(*r).strip() for r in rects).strip()
            left, bottom, _, top = rects[0]
            before = layer.get_text_bounded(left - 100, bottom, left, top)
            _, bottom, right, top = rects[-1]
            after = layer.get_text_bounded(right, bottom, right + 100, top)
            links.append(
                PdfLink(
                    bbox=box,
                    text=text,
                    before=before[-50:],
                    after=after[:50],
                    target=target,
                    uri=uri,
                )
            )
    return links


def bookmark_locations(
    path: Path, meta: DocumentMeta, maps, should_stop=None
) -> dict[str, float]:
    shared = {
        (chapter.start_page, chapter.start_heading): chapter.slug
        for previous, chapter in zip(meta.chapters, meta.chapters[1:], strict=False)
        if previous.end_page == chapter.start_page and chapter.start_heading
    }
    if not shared:
        return {}
    found = {}
    # The iterator owns borrowed document handles. Resume it only under the
    # gate, and close both the iterator and its document before leaving the scan.
    with PDF_GATE.acquire(interactive=False):
        doc = pdf.PdfDocument(path)
    toc = doc.get_toc()
    try:
        while True:
            check_scan(should_stop)
            with PDF_GATE.acquire(interactive=False):
                deadline = monotonic() + 0.015
                for mark in toc:
                    check_scan(should_stop)
                    try:
                        if dest := mark.get_dest():
                            key = dest.get_index() + 1, mark.get_title()
                            if (
                                (slug := shared.get(key))
                                and (target := dest_target(doc, dest.raw, maps))
                                and target.y is not None
                            ):
                                found[slug] = target.y
                    except Exception:
                        logger.warning(
                            "PDF bookmark location unavailable", exc_info=True
                        )
                    if PDF_GATE.should_yield(deadline):
                        break
                else:
                    return found
    finally:
        with PDF_GATE.acquire(interactive=False):
            try:
                toc.close()
            finally:
                doc.close()


def build(path: Path, meta: DocumentMeta | None = None, should_stop=None) -> LinkIndex:
    index = LinkIndex()
    maps = {}

    def visit(doc, i):
        try:
            with closing(doc[i]) as page:
                links = extract_page(doc, page, i, maps)
            if links:
                index.pages[i + 1] = links
        except Exception:
            logger.warning("PDF links unavailable on page %d", i + 1, exc_info=True)

    background_pages(path, visit, should_stop)
    if meta:
        index.bookmark_y = bookmark_locations(path, meta, maps, should_stop)
    return index


def load(directory: Path) -> LinkIndex | None:
    try:
        data = json.loads((directory / "links.json").read_bytes())
        if isinstance(data, dict) and data.get("version") == VERSION:
            return LinkIndex.model_validate(data)
    except (FileNotFoundError, ValueError):
        pass
    return None


def ensure(
    directory: Path, meta: DocumentMeta | None = None, should_stop=None
) -> LinkIndex:
    check_scan(should_stop)
    if (cached := load(directory)) is not None:
        return cached
    with FileLock(directory / ".links.lock"):
        if (cached := load(directory)) is not None:
            return cached
        index = build(directory / "source.pdf", meta, should_stop)
        check_scan(should_stop)
        write_model(directory / "links.json", index)
        return index
