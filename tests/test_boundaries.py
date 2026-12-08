import pytest

from readweb.adapters.pdf.textlayer import TextLayerIndex
from readweb.core import models as m
from readweb.core.chapters import chapters
from readweb.pipeline.normalize import signals
from readweb.renderer.flow import (
    Paragraph,
    SegmentSlot,
    assemble_slots,
    chapter_blocks,
    join_runs,
)


def para(page, text, kind="paragraph"):
    base = {"id": f"p{page:04}-{kind}", "page": page}
    t = m.TextRun(text=text)
    if kind == "paragraph":
        return m.ParagraphBlock(type=kind, runs=[t], **base)
    if kind == "heading":
        return m.HeadingBlock(type=kind, runs=[t], level=2, **base)
    if kind == "code":
        return m.CodeBlock(type=kind, code_text=text, **base)
    if kind == "list":
        return m.ListBlock(type=kind, items=[m.ListItem(runs=[t])], **base)
    if kind == "equation":
        return m.EquationBlock(type=kind, latex=text, **base)
    if kind == "table":
        return m.TableBlock(type=kind, crop="x.webp", **base)
    if kind == "figure":
        return m.FigureBlock(type=kind, crop="x.webp", **base)
    return m.FootnoteBlock(type="footnote", runs=[t], **base)


def sl(page, *blocks, failed=False):
    return m.Slice(
        index=page,
        normalizer_version="1",
        engine="fixture",
        engine_version="1",
        config_hash="00000000",
        status="failed" if failed else "ok",
        blocks=list(blocks),
        signals=signals(blocks, 1, 1, False),
    )


def build_flow(library, pages, states=None):
    _, _, meta, _, _ = library
    chapter = meta.chapters[0]
    states = states or ["ok"] * max(pages)
    chapter.end_page = len(states)
    return assemble_slots(
        meta,
        chapter,
        pages,
        TextLayerIndex(states=states, compounds=set(), repeated=set()),
        {},
        {},
    )


def held_paragraphs(items):
    return [
        b
        for item in items
        if isinstance(item, SegmentSlot)
        for part in item.parts
        for b in part.boxes
        if isinstance(b, m.ParagraphBlock)
    ]


@pytest.mark.parametrize("hard", ["equation", "list", "code"])
@pytest.mark.parametrize("side", [1, 2])
def test_hard_boundaries(library, hard, side):
    a, b = para(1, "Start here"), para(2, "and finish.")
    barrier = para(side, "x", hard)
    pages = {
        1: sl(1, a, barrier) if side == 1 else sl(1, a),
        2: sl(2, barrier, b) if side == 2 else sl(2, b),
    }
    items = build_flow(library, pages)
    assert [i.parts for i in items if isinstance(i, Paragraph)] == [[a], [b]]


@pytest.mark.parametrize("floating", ["figure", "footnote", "table"])
def test_move_floats(library, floating):
    a, b = para(1, "Start here"), para(2, "and finish.")
    float1, float2 = para(1, "x", floating), para(2, "y", floating)
    items = build_flow(library, {1: sl(1, a, float1), 2: sl(2, float2, b)})
    merged = next(i for i in items if isinstance(i, Paragraph))
    assert merged.parts[0] == a and merged.parts[-1] == b
    assert items.index(merged) < items.index(float1) < items.index(float2)


@pytest.mark.parametrize("side", [1, 2])
@pytest.mark.parametrize("neighbor", ["pending", "failed", "scan", "closed"])
def test_symmetric_release(library, side, neighbor):
    other = 3 - side
    a = para(side, "start here" if side == 2 else "Start here")
    pages = {side: sl(side, a)}
    states = ["ok", "ok"]
    if neighbor == "failed":
        pages[other] = sl(other, failed=True)
    if neighbor == "scan":
        states[other - 1] = "none"
    if neighbor == "closed":
        pages[other] = sl(other, para(other, "Independent."))
    items = build_flow(library, pages, states)
    active = [i for i in items if isinstance(i, Paragraph) and a in i.parts]
    if neighbor == "pending":
        assert not active and held_paragraphs(items) == [a]
    else:
        assert len(active) == 1


def test_chain(library):
    pars = [para(n, "continuing") for n in range(1, 7)]
    pages = {b.page: sl(b.page, b) for b in pars}
    items = build_flow(library, pages, ["ok"] * 7)
    assert not any(isinstance(i, Paragraph) for i in items)
    assert held_paragraphs(items) == pars
    items = build_flow(library, pages)
    assert len([i for i in items if isinstance(i, Paragraph)]) == 1


@pytest.mark.parametrize(
    ("prefix", "word", "trusted", "expected"),
    [
        ("ex-", "ample", True, "ex"),
        ("self-", "attention", True, "self-"),
        ("ex-", "ample", False, "ex-"),
    ],
)
def test_hyphens(prefix, word, trusted, expected):
    left = [m.TextRun(text=prefix)]
    idx = TextLayerIndex(
        states=["ok" if trusted else "none", "ok"],
        compounds={"self-attention"},
        repeated=set(),
    )
    assert (
        join_runs(left, [m.TextRun(text=word)], idx, (1, 2)) == ""
        and left[0].text == expected
    )


def test_chapters(library):
    _, _, meta, _, _ = library
    assert chapters(40, [])[1][0].slug == "full"
    assert [c.slug for c in chapters(41, [])[1]] == [
        "p0001-0020",
        "p0021-0040",
        "p0041-0041",
    ]
    toc = [
        m.TocEntry(
            title="One",
            level=1,
            page=3,
            children=[m.TocEntry(title="Two", level=2, page=20)],
        )
    ]
    _, units = chapters(150, toc)
    assert [(c.start_page, c.end_page) for c in units] == [(1, 3), (3, 20), (20, 150)]
    meta.chapters = units
    a, h, b = para(20, "end"), para(20, "Two", "heading"), para(20, "and begin")
    assert chapter_blocks(meta, units[1], 20, [a, h, b]) == [a]
    assert chapter_blocks(meta, units[2], 20, [a, h, b]) == [h, b]
    assert chapter_blocks(meta, units[1], 20, [a, b]) == []
    assert chapter_blocks(meta, units[2], 20, [a, b]) == [a, b]
    items = assemble_slots(meta, units[2], {20: sl(20, a, h, b)}, None, {}, {20: True})
    assert h in items
    # Fuzzy shared-page heading match (e.g. TOC "The Basics" vs printed "Chapter 2: The Basics")
    units[2] = units[2].model_copy(update={"start_heading": "The Basics"})
    h_fuzzy = para(20, "Chapter 2: The Basics", "heading")
    assert chapter_blocks(meta, units[2], 20, [a, h_fuzzy, b]) == [h_fuzzy, b]
    # Paragraph after chapter heading on shared page is released immediately (not held for prev page).
    b_closed = para(20, "and begin.")
    items_fuzzy = assemble_slots(
        meta, units[2], {20: sl(20, a, h_fuzzy, b_closed)}, None, {}, {20: True}
    )
    assert any(isinstance(i, Paragraph) and b_closed in i.parts for i in items_fuzzy)
    # Oversized chapter whose first child starts on the same page keeps parent chapter for title/intro.
    same_page_toc = [
        m.TocEntry(
            title="The Basics",
            level=1,
            page=20,
            children=[
                m.TocEntry(title="2.1 Problems", level=2, page=20),
                m.TocEntry(title="2.2 Proofs", level=2, page=70),
            ],
        )
    ]
    _, drilled = chapters(150, same_page_toc)
    assert [(c.start_page, c.end_page) for c in drilled] == [
        (1, 20),
        (20, 20),
        (20, 70),
        (70, 150),
    ]
    assert drilled[1].title == "The Basics"
    meta.chapters = drilled
    prev_end = para(20, "prev end.")
    ch_title = para(20, "Chapter 2: The Basics", "heading")
    intro = para(20, "Chapter intro.")
    sec_title = para(20, "2.1 Problems", "heading")
    sec_body = para(20, "First problem.")
    all_p20 = [prev_end, ch_title, intro, sec_title, sec_body]
    assert chapter_blocks(meta, drilled[0], 20, all_p20) == [prev_end]
    assert chapter_blocks(meta, drilled[1], 20, all_p20) == [ch_title, intro]
    assert chapter_blocks(meta, drilled[2], 20, all_p20) == [sec_title, sec_body]


def test_bridge_across_float_only_page(library):
    a = para(1, "Start here")
    fig = para(2, "x", "figure")
    b = para(3, "and finish.")
    items = build_flow(library, {1: sl(1, a), 2: sl(2, fig), 3: sl(3, b)})
    merged = next(i for i in items if isinstance(i, Paragraph))
    assert merged.parts[0] == a and merged.parts[-1] == b
    assert items.index(merged) < items.index(fig)
    # Pending hold must also work across a float-only page.
    held_items = build_flow(library, {1: sl(1, a), 2: sl(2, fig)}, ["ok", "ok", "ok"])
    assert not any(isinstance(i, Paragraph) for i in held_items)
    assert held_paragraphs(held_items) == [a]


def test_colon_footnote_and_isolated_caption(library):
    # Colon followed by lowercase stitches; colon followed by uppercase stays separate.
    c1, c2 = para(1, "operational meaning:"), para(2, "it is easy to show.")
    items = build_flow(library, {1: sl(1, c1), 2: sl(2, c2)})
    assert len([i for i in items if isinstance(i, Paragraph)]) == 1

    u1, u2 = para(1, "As follows:"), para(2, "Next section begins.")
    items2 = build_flow(library, {1: sl(1, u1), 2: sl(2, u2)})
    assert len([i for i in items2 if isinstance(i, Paragraph)]) == 2

    # Trailing footnote superscript does not make a closed sentence look open.
    fn_para = m.ParagraphBlock(
        type="paragraph",
        id="p0001-fn",
        page=1,
        runs=[m.TextRun(text="Ends cleanly."), m.MathRun(latex="^{3}")],
    )
    assert not signals([fn_para], 1, 1, False).ends_open

    # Isolated caption starting with '(' must not participate in stitching.
    cap = m.ParagraphBlock(
        type="paragraph",
        id="p0002-cap",
        page=2,
        role="caption",
        runs=[m.TextRun(text="(a) Orphan panel caption")],
    )
    assert not signals([cap], 1, 1, False).starts_continuation
