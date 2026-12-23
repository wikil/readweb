from collections.abc import Callable
from contextlib import closing, contextmanager
from io import BytesIO
from math import ceil, floor
from pathlib import Path
from threading import Condition
from time import monotonic
from typing import Literal

import pypdfium2 as pdf
from PIL import Image

from readweb.core.chapters import chapters
from readweb.core.models import BBox, DocumentMeta, PageInfo, TocEntry
from readweb.core.store import atomic_target


class InteractivePdfGate:
    """Serialize PDFium calls and give queued foreground work first access."""

    def __init__(self):
        self._condition = Condition()
        self._busy = False
        self._interactive_waiters = 0

    @contextmanager
    def acquire(self, *, interactive: bool = True):
        with self._condition:
            if interactive:
                self._interactive_waiters += 1
            try:
                self._condition.wait_for(
                    lambda: (
                        not self._busy
                        and (interactive or not self._interactive_waiters)
                    )
                )
                self._busy = True
            finally:
                if interactive:
                    self._interactive_waiters -= 1
        try:
            yield
        finally:
            with self._condition:
                self._busy = False
                self._condition.notify_all()

    def should_yield(self, deadline: float) -> bool:
        with self._condition:
            return self._interactive_waiters > 0 or monotonic() >= deadline


PDF_GATE = InteractivePdfGate()

# Scale and WebP quality. Bump the reader's r query parameter when these change.
PAGE_TIERS = {"std": (2.0, 90), "med": (2.6, 88), "hq": (3.5, 88)}


class ScanCancelled(Exception):
    pass


def check_scan(should_stop):
    if should_stop and should_stop():
        raise ScanCancelled


def background_pages(path: Path, visit, should_stop=None, *, indices=None):
    """Run a page visitor while its document and page are valid inside the gate."""
    start = 0
    while True:
        check_scan(should_stop)
        with PDF_GATE.acquire(interactive=False):
            deadline = monotonic() + 0.015
            with closing(pdf.PdfDocument(path)) as doc:
                total = len(doc) if indices is None else len(indices)
                while start < total:
                    check_scan(should_stop)
                    if (
                        visit(doc, start if indices is None else indices[start])
                        is False
                    ):
                        return
                    start += 1
                    if PDF_GATE.should_yield(deadline):
                        break
                if start == total:
                    return


class PageLimitExceeded(ValueError):
    pass


def probe(
    path: Path, digest: str, title: str, max_pages: int | None = None
) -> DocumentMeta:
    with PDF_GATE.acquire(), closing(pdf.PdfDocument(path)) as doc:
        if max_pages is not None and len(doc) > max_pages:
            raise PageLimitExceeded("PDF page limit exceeded")
        pages = []
        for i in range(len(doc)):
            w, h = doc.get_page_size(i)
            pages.append(
                PageInfo(
                    index=i + 1,
                    width_pt=w,
                    height_pt=h,
                    label=doc.get_page_label(i) or None,
                )
            )
        toc, parents = [], []
        for mark in doc.get_toc():
            dest = mark.get_dest()
            idx = dest.get_index() if dest else None
            if idx is None or not 0 <= idx < len(doc):
                continue
            while parents and parents[-1][0] >= mark.level:
                parents.pop()
            entry = TocEntry(
                title=mark.get_title(), level=len(parents) + 1, page=idx + 1
            )
            (parents[-1][1].children if parents else toc).append(entry)
            parents.append((mark.level, entry))
        strategy, units = chapters(len(doc), toc)
        return DocumentMeta(
            doc_id=digest[:12],
            sha256=digest,
            title=doc.get_metadata_dict().get("Title") or title,
            page_count=len(doc),
            pages=pages,
            toc=toc,
            chapters=units,
            chaptering=strategy,
        )


def image(
    path: Path, page_num: int, scale: float = 2, *, interactive: bool = True
) -> Image.Image:
    with (
        PDF_GATE.acquire(interactive=interactive),
        closing(pdf.PdfDocument(path)) as doc,
        closing(doc[page_num - 1]) as page,
    ):
        # Limit very large poster pages while retaining their aspect ratio.
        with closing(
            page.render(scale=min(scale, 4000 / max(page.get_size())))
        ) as bitmap:
            return bitmap.to_pil().convert("RGB")


def page_image(directory: Path, page_num: int, commit=None) -> Path:
    path = directory / "pages" / f"p{page_num:04}.webp"
    if not path.exists():
        scale, quality = PAGE_TIERS["std"]
        with (
            image(directory / "source.pdf", page_num, scale) as original,
            BytesIO() as encoded,
        ):
            original.save(encoded, "WEBP", quality=quality)

            def save():
                with atomic_target(path) as temp:
                    temp.write_bytes(encoded.getbuffer())

            (commit or (lambda do: do()))(save)
    return path


def detail_page_webp(
    directory: Path,
    page_num: int,
    tier: Literal["med", "hq"],
    check_active: Callable[[], None],
) -> bytes:
    """Render in memory, allowing the caller to abort before each expensive step."""
    scale, quality = PAGE_TIERS[tier]
    check_active()
    with image(directory / "source.pdf", page_num, scale) as original:
        check_active()
        with BytesIO() as encoded:
            original.save(encoded, "WEBP", quality=quality)
            return encoded.getvalue()


def crop_page(
    directory: Path,
    engine_dir: Path,
    page_num: int,
    block_id: str,
    box: BBox,
    revision: str | None = None,
    commit=None,
) -> str:
    name = f"{block_id}-{revision}.webp" if revision else f"{block_id}.webp"
    target = engine_dir / "crops" / name
    with Image.open(page_image(directory, page_num, commit)) as img:
        x0, y0, x1, y1 = box
        crop = img.crop(
            (
                floor(x0 * img.width),
                floor(y0 * img.height),
                ceil(x1 * img.width),
                ceil(y1 * img.height),
            )
        )
        with crop, BytesIO() as encoded:
            crop.save(encoded, "WEBP", quality=92)

            def save():
                with atomic_target(target) as temp:
                    temp.write_bytes(encoded.getbuffer())

            (commit or (lambda do: do()))(save)
    return name


def page_region(page, box: BBox):
    conv = pdf.PdfPosConv(page, (0, 0, 10000, 10000, 0))
    x0, y0, x1, y1 = box
    a, b = conv.to_page(round(x0 * 10000), round(y0 * 10000))
    c, d = conv.to_page(round(x1 * 10000), round(y1 * 10000))
    return min(a, c), min(b, d), max(a, c), max(b, d)


def visible_bbox(page, rect) -> BBox:
    conv = pdf.PdfPosConv(page, (0, 0, 10000, 10000, 0))
    a, b = conv.to_bitmap(rect[0], rect[1])
    c, d = conv.to_bitmap(rect[2], rect[3])
    return (
        max(0, min(a, c) / 10000),
        max(0, min(b, d) / 10000),
        min(1, max(a, c) / 10000),
        min(1, max(b, d) / 10000),
    )
