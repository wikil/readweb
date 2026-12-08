from contextlib import closing
from math import ceil, floor
from pathlib import Path
from threading import RLock

import pypdfium2 as pdf
from PIL import Image

from readweb.core.chapters import chapters
from readweb.core.models import BBox, DocumentMeta, PageInfo, TocEntry
from readweb.core.store import atomic_target

# PDFium is not thread-safe, even across distinct documents.
PDF_LOCK = RLock()


def probe(path: Path, digest: str, title: str) -> DocumentMeta:
    with PDF_LOCK, pdf.PdfDocument(path) as doc:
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


def image(path: Path, page_num: int, scale: float = 2) -> Image.Image:
    with PDF_LOCK, pdf.PdfDocument(path) as doc, closing(doc[page_num - 1]) as page:
        # Limit very large poster pages while retaining their aspect ratio.
        with closing(
            page.render(scale=min(scale, 4000 / max(page.get_size())))
        ) as bitmap:
            return bitmap.to_pil().convert("RGB")


def page_image(directory: Path, page_num: int) -> Path:
    path = directory / "pages" / f"p{page_num:04}.webp"
    if not path.exists():
        with atomic_target(path) as temp:
            image(directory / "source.pdf", page_num).save(temp, "WEBP", quality=90)
    return path


def crop_page(
    directory: Path, engine_dir: Path, page_num: int, block_id: str, box: BBox
) -> str:
    name = f"{block_id}.webp"
    target = engine_dir / "crops" / name
    with Image.open(page_image(directory, page_num)) as img:
        x0, y0, x1, y1 = box
        crop = img.crop(
            (
                floor(x0 * img.width),
                floor(y0 * img.height),
                ceil(x1 * img.width),
                ceil(y1 * img.height),
            )
        )
        with atomic_target(target) as temp:
            crop.save(temp, "WEBP", quality=92)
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
