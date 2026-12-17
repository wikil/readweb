"""Small synthetic book, including a shared page. No external assets or OCR."""

from dataclasses import asdict
from pathlib import Path

from readweb.core import models as m
from readweb.core.chapters import chapters
from readweb.pipeline.normalize import signals
from readweb.renderer.flow import assemble_slots, compute_slot_diff
from readweb.renderer.render import chapter_html, item_renderer


def entry(title, page, level=1, children=()):
    return m.TocEntry(title=title, page=page, level=level, children=list(children))


def book(toc=None, *, count=4, maximum=120, short=0):
    if toc is None:
        toc = [
            entry("First", 1, children=[entry("Closing section", 3, 2)]),
            entry("Second", 3),
        ]
    strategy, units = chapters(count, toc, short=short, maximum=maximum, group=2)
    return m.DocumentMeta(
        doc_id="0123456789ab",
        sha256="0" * 64,
        title="Synthetic reader fixture",
        page_count=count,
        toc=toc,
        chapters=units,
        chaptering=strategy,
        pages=[
            m.PageInfo(index=i, width_pt=600, height_pt=800)
            for i in range(1, count + 1)
        ],
    )


def ready(page, *titles):
    blocks = []
    for i, title in enumerate(titles):
        blocks.append(
            m.HeadingBlock(
                id=f"p{page:04}-b{i * 2 + 1:02}",
                page=page,
                type="heading",
                level=2 + i % 5,
                runs=[m.TextRun(text=title)],
            )
        )
        blocks.append(
            m.ParagraphBlock(
                id=f"p{page:04}-b{i * 2 + 2:02}",
                page=page,
                type="paragraph",
                runs=[
                    m.TextRun(
                        text="A synthetic paragraph for scrolling and testing. " * 24
                    )
                ],
            )
        )
    return m.Slice(
        index=page,
        normalizer_version="8",
        engine="fixture",
        engine_version="1",
        config_hash="12345678",
        status="ok",
        blocks=blocks,
        signals=signals(blocks, 1, 1, False),
    )


def render(meta, chapter, slices, *, workbench=True):
    return chapter_html(
        Path(__file__).parent,
        meta,
        chapter,
        workbench=workbench,
        state=m.DocumentState(),
        inputs=(slices, None, {}, {}),
    )


def batches(meta, chapter, before, after):
    def items(slices):
        return assemble_slots(meta, chapter, slices, None, {}, {})

    changes = compute_slot_diff(
        items(before), items(after), item_renderer(meta, chapter, after, None, {})
    )
    return [asdict(change) for change in changes]
