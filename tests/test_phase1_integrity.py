from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pypdfium2 as pdf
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.annotations import Link
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    Fit,
    FloatObject,
    NameObject,
)

from readweb.adapters.pdf.adapter import probe
from readweb.adapters.pdf.links import PdfLink
from readweb.adapters.pdf.links import build as build_links
from readweb.adapters.pdf.textlayer import build, ensure, load, record_ocr_language
from readweb.app.web import create_app
from readweb.core import models as m
from readweb.core.store import Store, write_model
from readweb.pipeline.link_runs import bind_links
from readweb.pipeline.normalize import flagged, normalize
from readweb.pipeline.parse import start_indexes
from readweb.renderer.flow import SegmentSlot, SlotPart
from readweb.renderer.render import chapter_html, item_renderer

INFO = m.EngineInfo(
    name="test", version="1", compat_version="1", config_hash="12345678"
)
STAMP = datetime(2026, 1, 1, tzinfo=UTC)


def text_page(writer, commands=()):
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    return page


def line(x, y, text, size=10):
    return f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm ({text}) Tj ET"


def raw_block(text, bbox, label=m.RawLabel.TEXT, **kwargs):
    runs = [m.TextRun(text=text)] if isinstance(text, str) else text
    return m.RawBlock(label=label, bbox=bbox, runs=runs, **kwargs)


def result(page, blocks):
    return m.PageResult(
        page_num=page, status="ok", requested_at=STAMP, elapsed_ms=0, blocks=blocks
    )


def replay(path, blocks):
    meta = probe(path, "a" * 64, "synthetic")
    index = build(path, meta)
    return normalize(
        result(1, blocks), INFO, meta, index, path, lambda key, _: key + ".webp"
    )


@pytest.mark.parametrize(("drop", "expected"), [("heading", 5), ("wrapped", 6)])
def test_five_or_six_missing_words_on_dense_two_column_pdf(tmp_path, drop, expected):
    def word(n):
        return "w" + "".join(chr(97 + n // (26**i) % 26) for i in range(3))

    columns = [
        [[word(col * 250 + r * 10 + i) for i in range(10)] for r in range(25)]
        for col in range(2)
    ]
    if drop == "heading":
        columns[0][9] = "Distinct subheading identifies missing terms".split()
        for row, extra in zip(
            columns[1], "even more tokens are shown".split(), strict=False
        ):
            row.append(extra)
    else:
        columns[0][9][-3:] = "obscure specimen markers".split()
        columns[0][10][:3] = "continue below intact".split()
    parsed = [[row[:] for row in column] for column in columns]
    if drop == "heading":
        parsed[0][9] = []
    else:
        parsed[0][9] = parsed[0][9][:-3]
        parsed[0][10] = parsed[0][10][3:]
    commands = [
        line(x, 748 - 10 * i, " ".join(row), size=8.5)
        for x, col in zip((40, 325), columns, strict=True)
        for i, row in enumerate(col)
    ]
    writer = PdfWriter()
    text_page(writer, commands)
    path = tmp_path / "dense.pdf"
    writer.write(path)
    blocks = []
    for col, rows in enumerate(parsed):
        for row, tokens in enumerate(rows):
            if tokens:
                x = (40, 325)[col] / 612
                y = (792 - (748 - 10 * row)) / 792
                blocks.append(
                    raw_block(" ".join(tokens), (x, y - 0.012, x + 0.40, y + 0.004))
                )
    sl = replay(path, blocks)
    assert sl.signals.text_recall == pytest.approx((500 - expected) / 500)
    assert sl.signals.max_missing_run == expected
    assert flagged(sl.signals)
    print(
        f"{drop}: recall={sl.signals.text_recall:.3f}, max_missing_run={sl.signals.max_missing_run}"
    )


def test_gap_and_gutter_do_not_join_three_word_segments(tmp_path):
    writer = PdfWriter()
    text_page(
        writer,
        [
            line(45, 720, "Clear useful prose with several complete words."),
            line(45, 695, "nearby omitted left"),
            line(326, 695, "across another column"),
            line(45, 630, "across distant baseline"),
        ],
    )
    path = tmp_path / "gutter.pdf"
    writer.write(path)
    sl = replay(
        path,
        [
            raw_block(
                "Clear useful prose with several complete words.",
                (0.06, 0.08, 0.5, 0.10),
            )
        ],
    )
    assert sl.signals.max_missing_run == 3


def test_position_exemptions_for_visible_table_math_and_watermark(tmp_path):
    writer = PdfWriter()
    text_page(
        writer,
        [
            line(60, 725, "Known prose provides the exact same matching words"),
            line(60, 700, "Let x i n z w R define these inputs"),
            line(60, 650, "Hidden cells must avoid triggering missing checks"),
            line(60, 625, "A failed equation crop retains this source"),
            line(60, 600, "A fallback crop also retains this original"),
            "BT /F1 10 Tf 0 1 -1 0 22 280 Tm (arXiv stamp appears in a margin) Tj ET",
        ],
    )
    path = tmp_path / "exceptions.pdf"
    writer.write(path)
    sl = replay(
        path,
        [
            raw_block(
                "Known prose provides the exact same matching words",
                (0.08, 0.07, 0.9, 0.10),
            ),
            raw_block(
                [
                    m.TextRun(text="Let "),
                    m.MathRun(latex="x+i+n+z+w+R"),
                    m.TextRun(text=" define these inputs"),
                ],
                (0.08, 0.10, 0.9, 0.13),
            ),
            raw_block("", (0.08, 0.16, 0.9, 0.19), m.RawLabel.TABLE),
            raw_block(
                "", (0.08, 0.197, 0.9, 0.22), m.RawLabel.FORMULA, latex=r"\broken{"
            ),
            raw_block("", (0.08, 0.229, 0.9, 0.25), m.RawLabel.UNKNOWN),
            raw_block(
                "arXiv stamp appears in a margin",
                (0.01, 0.39, 0.06, 0.66),
                m.RawLabel.PAGE_HEADER,
            ),
        ],
    )
    assert sl.signals.max_missing_run == 0 and not flagged(sl.signals)
    assert [b.type for b in sl.blocks][-3:] == ["table", "equation", "fallback"]


def test_link_annotations_styles_math_and_shared_redirect(tmp_path):
    writer = PdfWriter()
    text_page(
        writer,
        [
            line(48, 724, "Jump to"),
            line(48, 710, "boundary"),
            line(48, 682, "[12]"),
            line(48, 651, "Visit resource"),
            line(48, 624, "unsafe"),
        ],
    )
    text_page(writer, [line(48, 605, "New chapter", size=17)])
    text_page(writer)
    jump = Link(rect=(0, 0, 612, 792), target_page_index=1, fit=Fit.xyz(0, 600, None))
    jump[NameObject("/QuadPoints")] = ArrayObject(
        [
            FloatObject(v)
            for v in (
                47,
                734,
                86,
                734,
                47,
                721,
                86,
                721,
                47,
                718,
                92,
                718,
                47,
                706,
                92,
                706,
            )
        ]
    )
    writer.add_annotation(0, jump)
    action = writer.add_annotation(
        0, Link(rect=(46, 679, 68, 692), target_page_index=2, fit=Fit.xyz(0, 500, None))
    )
    action[NameObject("/A")] = DictionaryObject(
        {
            NameObject("/S"): NameObject("/GoTo"),
            NameObject("/D"): action.pop("/Dest"),
        }
    )
    writer.add_annotation(
        0, Link(rect=(46, 648, 119, 661), url="https://example.test/resource")
    )
    writer.add_annotation(0, Link(rect=(46, 621, 83, 632), url="javascript:alert(1)"))
    writer.add_annotation(
        0, Link(rect=(46, 400, 83, 440), url="https://example.test/image")
    )
    external = writer.add_annotation(
        0, Link(rect=(46, 621, 83, 632), url="https://example.test")
    )
    external["/A"][NameObject("/S")] = NameObject("/Launch")
    writer.add_outline_item(
        title="New chapter", page_number=1, fit=Fit.xyz(0, 600, None)
    )
    source = tmp_path / "links.pdf"
    writer.write(source)
    root = tmp_path / "store"
    directory, meta = Store(root).import_pdf(source, probe)
    old = m.Chapter(slug="old", kind="chapter", title="Old", start_page=1, end_page=2)
    new = m.Chapter(
        slug="new",
        kind="chapter",
        title="New chapter",
        start_page=2,
        end_page=3,
        start_heading="New chapter",
    )
    meta.chapters = [old, new]
    write_model(directory / "meta.json", meta)
    links = build_links(source, meta)
    jump, action, uri, graphic = links.pages[1]
    assert jump.bbox == pytest.approx(
        (47 / 612, 58 / 792, 92 / 612, 86 / 792), abs=0.00011
    )
    assert jump.text == "Jump to boundary"
    assert jump.target.page == 2 and jump.target.y == pytest.approx(
        192 / 792, abs=0.0001
    )
    assert action.target.page == 3 and action.target.y == pytest.approx(
        292 / 792, abs=0.0001
    )
    assert uri.uri == "https://example.test/resource"
    assert graphic.uri == "https://example.test/image" and graphic.text == ""
    assert links.bookmark_y["new"] == jump.target.y
    write_model(directory / "links.json", links)
    index = ensure(directory, meta)
    sl = normalize(
        result(
            1,
            [
                raw_block(
                    [m.TextRun(text="Jump to ", bold=True), m.TextRun(text="boundary")],
                    (0.06, 0.06, 0.25, 0.12),
                ),
                raw_block([m.MathRun(latex="[12]")], (0.06, 0.117, 0.25, 0.15)),
                raw_block("Visit resource", (0.06, 0.16, 0.25, 0.19)),
                raw_block("unsafe", (0.06, 0.20, 0.25, 0.23)),
            ],
        ),
        INFO,
        meta,
        index,
        source,
        lambda *_: "unused.webp",
        links,
    )
    engine = directory / "engines" / INFO.namespace
    write_model(engine / "info.json", INFO)
    write_model(engine / "slices/p0001.json", sl)
    Store.activate(directory, INFO.namespace)
    dom = BeautifulSoup(chapter_html(directory, meta, old), "html5lib")
    anchor = dom.select_one('article a[href*="/@p2"]')
    assert anchor.get_text() == "Jump to boundary" and anchor.strong.text == "Jump to "
    assert anchor["href"] == f"/read/{meta.doc_id}/@p2?y={jump.target.y:.3f}"
    assert (
        dom.select_one('article a[href$="/new#page-3"] .math-inline')["data-latex"]
        == "[12]"
    )
    assert dom.select_one('article a[href^="https:"]').text == "Visit resource"
    assert not dom.select('article a[href^="javascript:"]')

    client = TestClient(create_app(root), base_url="http://localhost")
    path = f"/read/{meta.doc_id}/@p2"

    def response(suffix):
        return client.get(path + suffix, follow_redirects=False)

    assert response("?y=.10").headers["location"].endswith("/old#page-2")
    assert response("").status_code == 302
    assert response("?y=.90").headers["location"].endswith("/new#page-2")
    page_two = sl.model_copy(
        update={
            "index": 2,
            "blocks": [
                m.ParagraphBlock(
                    id="p0002-b01",
                    page=2,
                    type="paragraph",
                    runs=[m.TextRun(text="Prior.")],
                ),
                m.HeadingBlock(
                    id="p0002-b02",
                    page=2,
                    bbox=(0.1, 0.5, 0.9, 0.55),
                    type="heading",
                    level=2,
                    runs=[m.TextRun(text="New chapter")],
                ),
            ],
        }
    )
    write_model(engine / "slices/p0002.json", page_two)
    assert response("?y=.40").headers["location"].endswith("/old#page-2")
    assert response("?y=.55").headers["location"].endswith("/new#page-2")
    after = BeautifulSoup(chapter_html(directory, meta, old), "html5lib")
    assert after.select_one('article a[href*="/@p2"]')["href"] == anchor["href"]


def test_inline_link_expands_only_short_math_reference_and_drops_ambiguity():
    box = (0.1, 0.1, 0.9, 0.2)
    target = m.PdfLinkTarget(page=2)
    source = result(1, [raw_block("", box)])
    runs = [[m.TextRun(text="Reference "), m.MathRun(latex="[12]")]]
    bind_links(source, runs, [PdfLink(bbox=box, text="12", target=target)])
    assert runs[0][1] == m.MathRun(latex="[12]", pdf_target=target)

    runs = [[m.TextRun(text="First name, then repeat name.")]]
    bind_links(source, runs, [PdfLink(bbox=box, text="name", target=target)])
    assert runs[0] == [m.TextRun(text="First name, then repeat name.")]


def test_atomic_state_updates_preserve_progress_overrides_and_generation(tmp_path):
    progress = m.ReadingProgress(
        chapter_slug="full", page=4, page_offset=0.5, updated_at=STAMP
    )
    Store.update_state(
        tmp_path,
        lambda state: state.model_copy(
            update={
                "progress": progress,
                "render_gen": 8,
                "last_opened_at": STAMP,
            }
        ),
    )

    def mutate(page):
        Store.activate(tmp_path, f"engine-{page}")
        Store.update_state(
            tmp_path, lambda state: state.page_overrides.update({page: str(page)})
        )

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(mutate, range(1, 41)))
    state = Store.read_state(tmp_path)
    assert state.page_overrides == {i: str(i) for i in range(1, 41)}
    assert (state.progress, state.render_gen, state.last_opened_at) == (
        progress,
        8,
        STAMP,
    )


def test_textlayer_rebuild_readiness_language_and_ocr_one_time(tmp_path):
    writer = PdfWriter()
    text_page(
        writer,
        [
            line(
                48, 724, "This text remains readable before any page has been parsed."
            ),
            line(
                48,
                700,
                "A second sentence confirms the language of this English chapter.",
            ),
        ],
    )
    text_page(writer)
    source = tmp_path / "test.pdf"
    writer.write(source)
    directory, meta = Store(tmp_path / "store").import_pdf(source, probe)
    text_ch = m.Chapter(
        slug="text", kind="pages", title="One", start_page=1, end_page=1
    )
    scan_ch = m.Chapter(
        slug="scan", kind="pages", title="Two", start_page=2, end_page=2
    )
    meta.chapters = [text_ch, scan_ch]
    (directory / "textlayer.json").write_text(
        '{"states":[],"compounds":[],"repeated":[]}'
    )
    assert load(directory) is None
    job = start_indexes(directory, meta)
    index, _ = job.wait()
    assert job.ready.is_set() and index.states == ["ok", "none"]
    assert index.chapter_languages == {"text": "en", "scan": "en"}
    assert (
        BeautifulSoup(chapter_html(directory, meta, text_ch), "html5lib").html["lang"]
        == "en"
    )
    scan_writer = PdfWriter()
    text_page(scan_writer)
    scan_source = tmp_path / "scan.pdf"
    scan_writer.write(scan_source)
    directory, meta = Store(tmp_path / "store").import_pdf(scan_source, probe)
    index = start_indexes(directory, meta).wait()[0]
    assert index.chapter_languages == {"full": ""}
    for text in [
        "Un premier résultat de reconnaissance contient des phrases françaises avec plusieurs mots.",
        "This is clearly written in English with enough text to detect the correct language.",
    ]:
        sl = m.Slice(
            index=1,
            normalizer_version="8",
            engine="test",
            engine_version="1",
            config_hash="12345678",
            status="ok",
            blocks=[
                m.ParagraphBlock(
                    id="p0001-b01",
                    page=1,
                    type="paragraph",
                    runs=[m.TextRun(text=text)],
                ),
            ],
        )
        record_ocr_language(directory, meta, index, sl)
    assert load(directory).chapter_languages == {"full": "fr"}


def test_index_failures_are_isolated_to_one_page(tmp_path, monkeypatch):
    writer = PdfWriter()
    text_page(writer, [line(40, 700, "Valid first page")])
    text_page(writer, [line(40, 700, "Damaged second page")])
    text_page(writer, [line(40, 700, "Valid end page")])
    source = tmp_path / "broken-page.pdf"
    writer.write(source)
    original = pdf.PdfDocument.__getitem__

    def page(doc, n):
        if n == 1:
            raise RuntimeError("synthetic broken PDF page")
        return original(doc, n)

    monkeypatch.setattr(pdf.PdfDocument, "__getitem__", page)
    assert build(source).states == ["ok", "unreliable", "ok"]
    assert build_links(source).version == "1"


def test_transient_failed_slice_never_becomes_terminal_on_disk(library):
    from readweb.pipeline.parse import parse

    _, directory, meta, engine, plugin = library
    ok = plugin.results[0].model_copy()
    plugin.results[0] = ok.model_copy(
        update={"status": "failed", "error_kind": "transient"}
    )
    sl = list(parse(directory, meta, engine, plugin, [1]))[0][1]
    assert sl.status == "failed" and sl.error_kind == "transient"
    assert (
        not (engine / "raw/p0001.json").exists()
        and not (engine / "slices/p0001.json").exists()
    )
    plugin.results[0] = ok.model_copy(
        update={"status": "failed", "error_kind": "fatal"}
    )
    list(parse(directory, meta, engine, plugin, [1]))
    assert (
        m.Slice.model_validate_json(
            (engine / "slices/p0001.json").read_bytes()
        ).error_kind
        == "fatal"
    )


def test_all_crop_types_reserve_intrinsic_dimensions(library):
    _, _, meta, _, _ = library
    chapter = meta.chapters[0]
    page = meta.pages[0]
    common = {"page": 1, "bbox": (0.1, 0.2, 0.8, 0.5)}
    blocks = [
        m.FigureBlock(type="figure", crop="p0001-b01.webp", id="p0001-b01", **common),
        m.TableBlock(type="table", crop="p0001-b02.webp", id="p0001-b02", **common),
        m.FallbackBlock(
            type="fallback",
            crop="p0001-b03.webp",
            reason="fixture",
            id="p0001-b03",
            **common,
        ),
        m.EquationBlock(
            type="equation", latex=r"\bad_command{", id="p0001-b04", **common
        ),
        m.ParagraphBlock(
            type="paragraph",
            runs=[m.TextRun(text="An open paragraph")],
            id="p0001-b05",
            **common,
        ),
    ]
    sl = m.Slice(
        index=1,
        normalizer_version="8",
        engine="test",
        engine_version="1",
        config_hash="12345678",
        status="ok",
        blocks=blocks,
    )
    render = item_renderer(meta, chapter, {1: sl}, None, {1: INFO.namespace})
    hold = SegmentSlot("p0001:tail", (SlotPart("p0001:tail", 1, False, (blocks[-1],)),))
    dom = BeautifulSoup(
        "".join(render(item) for item in [*blocks[:-1], hold]), "html5lib"
    )
    crops = dom.select("img")
    assert len(crops) == 5
    for img in crops:
        assert (int(img["width"]), int(img["height"])) == (
            round(0.7 * page.width_pt),
            round(0.3 * page.height_pt),
        )
        assert INFO.namespace in img["src"] and "?v=" in img["src"]
