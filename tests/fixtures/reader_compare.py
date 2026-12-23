"""Raster-only PDF and corresponding synthetic parser output, in visible page coordinates."""

import textwrap
from dataclasses import asdict

from fixtures.reader_toc import book, entry
from PIL import Image, ImageDraw

from readweb.core import models as m
from readweb.core.store import write_model
from readweb.pipeline.normalize import VERSION, signals
from readweb.renderer.flow import assemble_slots, compute_slot_diff
from readweb.renderer.render import chapter_html, item_renderer

META = book([entry("First", 1), entry("Last", 12)], count=14)
META.pages[8].width_pt = 1200
META.pages[8].height_pt = 2400
CHAPTER = META.chapters[0]
START = f"/read/{META.doc_id}/{CHAPTER.slug}"
API = f"/api/docs/{META.doc_id}/annotations"
ROOT = f"/assets/{META.doc_id}/pages"
NS = "fixture@1-12345678"
LONG = "Reading from a fixed point across line wraps and changes in column width. " * 80
DEFERRED = "Words on a freshly unlocked page."


def raster_page(info):
    n = info.index
    image = Image.new("RGB", (int(info.width_pt), int(info.height_pt)), "white")
    draw = ImageDraw.Draw(image)
    blocks = []

    def attrs(bbox):
        return dict(id=f"p{n:04}-b{len(blocks) + 1:02}", page=n, bbox=bbox)

    def runs(text, bbox):
        x, y, right, bottom = bbox
        rect = (
            x * image.width,
            y * image.height,
            right * image.width,
            bottom * image.height,
        )
        draw.rectangle(rect, outline="#6284a1")
        lines = textwrap.wrap(text, int((rect[2] - rect[0]) / 6))
        for i, line in enumerate(lines[: int((rect[3] - rect[1]) / 12)]):
            draw.text((rect[0] + 2, rect[1] + i * 12), line, fill="black")
        return [m.TextRun(text=text)]

    def paragraph(text, bbox=(0.08, 0.06, 0.92, 0.94)):
        blocks.append(
            m.ParagraphBlock(type="paragraph", runs=runs(text, bbox), **attrs(bbox))
        )

    if n == 1:
        paragraph(LONG.rstrip())
    elif n == 2:
        paragraph("Left column source. " * 52, (0.08, 0.1, 0.45, 0.9))
        paragraph("Right column source. " * 52, (0.55, 0.1, 0.92, 0.9))
        blocks[-1].runs.append(m.TextRun(text="Link", href="https://example.org/"))
    elif n in (3, 4):
        items = []
        for col in range(2):
            for i in range(8):
                x, y = 0.05 + col * 0.5, 0.07 + i * 0.11
                bbox = (x, y, x + 0.4, y + 0.08)
                item = m.ListItem(
                    runs=runs(f"Reference {n}.{col}.{i}. A journal citation.", bbox),
                    bbox=bbox,
                )
                if i == 2:
                    items[-1].children.append(item)
                else:
                    items.append(item)
        blocks.append(
            m.ListBlock(type="list", ordered=True, items=items, **attrs(items[0].bbox))
        )
    elif n == 5:
        paragraph(
            "The first half of the paragraph " * 26 + "continues",
            (0.1, 0.65, 0.9, 0.92),
        )
    elif n == 6:
        paragraph("on the next page. " * 50, (0.1, 0.05, 0.9, 0.34))
        paragraph("Unstitched paragraph. " * 24, (0.1, 0.5, 0.9, 0.8))
    elif n == 7:
        paragraph("Above the held region. " * 22, (0.1, 0.05, 0.9, 0.35))
        bbox = (0.25, 0.42, 0.75, 0.53)
        runs("a+b", bbox)
        blocks.append(m.EquationBlock(type="equation", latex="a+b", **attrs(bbox)))
        paragraph("This tail is waiting for page eight", (0.1, 0.7, 0.9, 0.88))
    elif n == 8:
        paragraph(DEFERRED)
    elif n == 9:
        for y in range(0, 2400, 10):
            draw.line((0, y, 1199, 2399 - y), fill="#416583", width=3)
    elif n == 11:
        paragraph("Broad region. " * 40, (0.1, 0.1, 0.9, 0.8))
        paragraph("Small region. " * 20, (0.3, 0.3, 0.7, 0.4))
    elif n == 12:
        paragraph("End of this chapter. " * 64, (0.1, 0.1, 0.9, 0.3))
        bbox = (0.1, 0.5, 0.9, 0.58)
        blocks.append(
            m.HeadingBlock(
                type="heading", level=1, runs=runs("Last", bbox), **attrs(bbox)
            )
        )
    else:
        paragraph(LONG.rstrip())
    sl = m.Slice(
        index=n,
        normalizer_version=VERSION,
        engine="fixture",
        engine_version="1",
        config_hash="12345678",
        status="failed" if n == 9 else "ok",
        blocks=blocks,
        signals=signals(blocks, 1, 1, n == 7),
    )
    return image, sl


def fixture(root):
    directory = root / META.doc_id
    write_model(directory / "meta.json", META)
    slices = {}
    images = []
    for info in META.pages:
        image, sl = raster_page(info)
        images.append(image)
        n = info.index
        slices[n] = sl
        write_model(directory / "engines" / NS / "slices" / f"p{n:04}.json", sl)
    images[0].save(
        directory / "source.pdf", save_all=True, append_images=images[1:], resolution=72
    )
    namespaces = dict.fromkeys(slices, NS)
    partial = {n: sl for n, sl in slices.items() if n != 8}
    html = chapter_html(
        directory,
        META,
        CHAPTER,
        workbench=True,
        state=m.DocumentState(),
        inputs=(partial, None, namespaces, {}),
    )
    # Model a translation extension already present when the reader starts.
    html = html.replace(
        "Right column source.",
        'Right column source.<span class="immersive-translate-target">右栏译文</span>',
        1,
    )
    batches = compute_slot_diff(
        assemble_slots(META, CHAPTER, partial, None, namespaces, {}),
        assemble_slots(META, CHAPTER, slices, None, namespaces, {}),
        item_renderer(META, CHAPTER, slices, None, namespaces),
    )
    return html, [asdict(batch) for batch in batches]
