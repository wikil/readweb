import pytest
from bs4 import BeautifulSoup

from readweb.core import models as m
from readweb.pipeline import normalize
from readweb.pipeline.parse import parse
from readweb.renderer.flow import assemble_slots
from readweb.renderer.render import chapter_html, env, item_renderer


def test_normalizer_version():
    assert normalize.VERSION == "10"


def test_legacy_list_item_without_bbox():
    item = m.ListItem.model_validate_json('{"runs":[{"type":"text","text":"Old"}]}')
    assert item.bbox is None
    assert env.get_template("blocks.html").module.list_items([item], None, None) == (
        "<li>Old</li>"
    )


@pytest.mark.parametrize(
    ("label", "role"),
    [
        (m.RawLabel.LIST_ITEM, None),
        (m.RawLabel.REFERENCE, "references"),
        (m.RawLabel.DOCUMENT_INDEX, "toc"),
    ],
)
def test_merged_list_item_coordinates(library, label, role):
    _, directory, meta, engine, plugin = library
    boxes = [(0.1, 0.1, 0.4, 0.2), (0.2, 0.2, 0.4, 0.3), (0.6, 0.1, 0.9, 0.2)]
    plugin.results[0].blocks = [
        m.RawBlock(label=label, bbox=box, runs=[m.TextRun(text=text)], list_level=level)
        for box, text, level in zip(
            boxes, ["First", "Child", "Last"], [0, 1, 0], strict=True
        )
    ]
    [(_, page, _)] = parse(directory, meta, engine, plugin, [1])
    [block] = page.blocks
    assert isinstance(block, m.ListBlock) and block.role == role
    first, last = block.items
    [child] = first.children
    assert [first.bbox, child.bbox, last.bbox] == boxes

    dom = BeautifulSoup(chapter_html(directory, meta, meta.chapters[0]), "html.parser")
    items = dom.select("article li")
    assert [li["data-bbox"] for li in items] == [",".join(map(str, b)) for b in boxes]
    assert dom.select_one("article li > ul > li").text == "Child"


@pytest.mark.parametrize(
    "texts",
    [
        ("Start", "here."),
        ("Start", "in the middle", "and finish."),
        ("Start", None, "after a figure."),
    ],
)
def test_stitched_paragraph_coordinates(texts):
    chapter = m.Chapter(
        slug="full", kind="full", title="Test", start_page=1, end_page=len(texts)
    )
    meta = m.DocumentMeta(
        doc_id="fixture",
        sha256="0" * 64,
        title="Test",
        page_count=len(texts),
        pages=[
            m.PageInfo(index=n, width_pt=612, height_pt=792)
            for n in range(1, len(texts) + 1)
        ],
        toc=[],
        chapters=[chapter],
        chaptering="full",
    )
    slices = {}
    for n, text in enumerate(texts, 1):
        attrs = dict(id=f"p{n:04}-b01", page=n, bbox=(0.1, 0.2, 0.9, n / 10 + 0.5))
        if text is None:
            block = m.FigureBlock(type="figure", crop="figure.webp", **attrs)
        else:
            block = m.ParagraphBlock(
                type="paragraph", runs=[m.TextRun(text=text)], **attrs
            )
        slices[n] = m.Slice(
            index=n,
            normalizer_version=normalize.VERSION,
            engine="fixture",
            engine_version="1",
            config_hash="12345678",
            status="ok",
            blocks=[block],
            signals=normalize.signals([block], 1, 1, False),
        )

    namespaces = dict.fromkeys(slices, "fixture")
    items = assemble_slots(meta, chapter, slices, None, namespaces, {})
    render = item_renderer(meta, chapter, slices, None, namespaces)
    dom = BeautifulSoup("".join(map(render, items)), "html.parser")
    [paragraph] = dom.find_all("p")
    assert paragraph["data-bbox"] == "0.1,0.2,0.9,0.6"
    assert paragraph.get_text() == " ".join(t for t in texts if t)
    assert "data-next-bbox" not in dom.select_one("#page-1").attrs
    assert all(not marker.contents for marker in dom.select(".page-marker"))
    markers = paragraph.select("a.page-marker")
    assert len(markers) == len(texts) - 1
    for n, marker in enumerate(markers, 2):
        assert marker["data-page"] == str(n)
        if texts[n - 1] is None:
            assert "data-next-bbox" not in marker.attrs
        else:
            assert marker["data-next-bbox"] == ",".join(
                map(str, slices[n].blocks[0].bbox)
            )


def test_held_crop_coordinates(library):
    _, directory, meta, engine, plugin = library
    [(_, page, _)] = parse(directory, meta, engine, plugin, [2])
    dom = BeautifulSoup(chapter_html(directory, meta, meta.chapters[0]), "html.parser")
    [crop] = dom.select('section[data-slot] img[src*="/held/"]')
    assert crop["data-page"] == "2"
    assert crop["data-bbox"] == ",".join(map(str, page.blocks[0].bbox))
    assert not dom.select('section[data-slot="p0001:full"] img[data-bbox]')
