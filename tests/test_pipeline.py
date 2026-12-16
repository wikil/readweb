import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pypdfium2 as pdf
import pytest
from bs4 import BeautifulSoup
from conftest import FIXTURES
from fastapi.testclient import TestClient
from PIL import Image

from readweb.adapters.pdf.adapter import PDF_GATE, crop_page, probe, visible_bbox
from readweb.adapters.pdf.plugin_base import RawBlock
from readweb.adapters.pdf.plugins.oxr import split_math
from readweb.adapters.pdf.textlayer import confidence, ensure
from readweb.app.web import create_app
from readweb.core import models as m
from readweb.core.store import write_model
from readweb.pipeline import normalize as norm
from readweb.pipeline.parse import parse


def test_store_and_replay(ready, tmp_path, monkeypatch):
    store, d, mta, e, p = ready
    copy = tmp_path / "different-name.pdf"
    shutil.copyfile(d / "source.pdf", copy)
    before = (d / "meta.json").read_bytes()
    assert store.import_pdf(copy, probe)[1] == mta
    assert (d / "meta.json").read_bytes() == before
    assert "text_layer" not in before.decode()
    assert (d / "textlayer.json").exists()
    assert p.calls == [1, 2]
    raw = (e / "raw/p0001.json").read_bytes()
    monkeypatch.setattr(norm, "VERSION", "next")
    sl = list(parse(d, mta, e, p, [1]))[0][1]
    assert (
        sl.normalizer_version == "next"
        and m.Slice.model_validate_json(sl.model_dump_json()) == sl
    )
    assert raw == (e / "raw/p0001.json").read_bytes() and p.calls == [1, 2]


def test_atomic(tmp_path):
    path = tmp_path / "state.json"

    def update(i):
        write_model(path, m.DocumentState(active_engine=str(i) * 4096))
        assert (
            len(m.DocumentState.model_validate_json(path.read_bytes()).active_engine)
            >= 4096
        )

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(update, range(30)))
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    "text",
    [
        "$5",
        "It costs $5 and $3.2 million.",
        r"pay \$5",
        "a $broken span",
        "a $x$ plus $broken",
    ],
)
def test_literal_dollars(text):
    assert split_math(text) == [m.TextRun(text=text)]


@pytest.mark.parametrize("text", ["$x$", "$$x$$"])
def test_math_delimiters(text):
    assert split_math(text) == [m.MathRun(latex="x")]


def test_source_coordinates(tmp_path):
    source = FIXTURES / "rotated.pdf"
    directory = tmp_path / "doc"
    directory.mkdir()
    shutil.copyfile(source, directory / "source.pdf")
    meta = probe(source, "abcd", "target")
    assert (meta.pages[0].width_pt, meta.pages[0].height_pt) == (150, 220)
    with (
        PDF_GATE.acquire(),
        pdf.PdfDocument(source) as pdfdoc,
        closing(pdfdoc[0]) as page,
    ):
        box = visible_bbox(page, (70, 90, 110, 120))
    assert box == pytest.approx((40 / 150, 30 / 220, 70 / 150, 70 / 220), abs=0.0001)
    name = crop_page(directory, tmp_path, 1, "target", box)
    with Image.open(tmp_path / "crops" / name) as img:
        assert img.getpixel((img.width // 2, img.height // 2))[0] > 245
        assert img.getpixel((img.width // 2, img.height // 2))[1] < 15
    from readweb.renderer.render import env

    eq = m.EquationBlock(type="equation", page=1, id="target", bbox=box, latex="x")
    html = BeautifulSoup(
        env.get_template("blocks.html").module.block(eq, "/doc", "ns", False),
        "html.parser",
    )
    assert tuple(map(float, html.button["data-bbox"].split(","))) == box


def test_html_snapshot(ready):
    store, d, mta, e, p = ready
    client = TestClient(create_app(store.root), base_url="http://localhost")
    url = f"/read/{mta.doc_id}"
    for path in ("/", url, url + "/full", f"/assets/{mta.doc_id}/pages/1"):
        assert client.get(path).status_code == 200
    dom = BeautifulSoup(client.get(url + "/full").text, "html.parser")
    assert dom.article.p.get_text() == "An example ends."
    assert dom.select_one('meta[name="dc.identifier"]')["content"].endswith("/full")
    assert dom.select_one('meta[name="dc.relation.ispartof"]')["content"].endswith(
        mta.sha256
    )
    assert dom.article["data-render-gen"] == "1"
    dom.article.attrs.clear()
    assert str(dom.article).strip() == (FIXTURES / "article.html").read_text().strip()
    assert all(
        not x.contents and x["translate"] == "no" for x in dom.select(".page-marker")
    )
    assert not dom.article.select('iframe,[style*="absolute"]')
    assert client.get(url + "/missing").status_code == 404
    # A second namespace must start with original pages, even with a complete first namespace.
    p.info = p.info.model_copy(update={"config_hash": "bbccddee"})
    from readweb.pipeline.parse import prepare

    prepare(store, d / "source.pdf", p)
    assert (
        len(
            BeautifulSoup(client.get(url + "/full").text, "html.parser").select(
                ".slice-placeholder"
            )
        )
        == 2
    )


@pytest.mark.parametrize(
    "fault", ["missing", "dropped", "unknown", "loop", "confidence"]
)
def test_visible_fault(library, fault):
    store, d, meta, e, p = library
    raw = p.results[0]
    b = raw.blocks[0]
    if fault == "missing":
        raw.blocks = []
    elif fault == "dropped":
        b.label = m.RawLabel.PAGE_HEADER
    elif fault == "unknown":
        b.label = m.RawLabel.UNKNOWN
    elif fault == "loop":
        b.runs = [m.TextRun(text="repeated " * 12)]
    else:
        b.confidence = 0.1
    sl = list(parse(d, meta, e, p, [1]))[0][1]
    dom = BeautifulSoup(
        TestClient(create_app(store.root), base_url="http://localhost")
        .get(f"/read/{meta.doc_id}/full")
        .text,
        "html.parser",
    )
    if fault in {"missing", "dropped"}:
        assert sl.signals.text_recall == 0 and dom.select_one("aside.notice button")
        assert sl.signals.suspect_dropped == (fault == "dropped")
    else:
        assert sl.blocks[0].type == "fallback"
        img = dom.select_one("[data-flag] img")
        assert (
            img
            and TestClient(create_app(store.root), base_url="http://localhost")
            .get(img["src"])
            .status_code
            == 200
        )


def test_semantics_and_sanitization(library):
    store, d, meta, e, p = library
    box = (0.1, 0.2, 0.9, 0.8)

    def raw(label, text="", **kwargs):
        return RawBlock(label=label, bbox=box, runs=[m.TextRun(text=text)], **kwargs)

    b = raw("text")
    b.runs = [
        m.TextRun(text="<unsafe>", href="javascript:alert(1)", bold=True),
        m.MathRun(latex="x+y"),
        m.TextRun(text="code", code=True),
    ]
    p.results[0].blocks = [
        b,
        raw("formula", latex="x"),
        raw("code", code_text="a<b"),
        raw(
            "table",
            table_html='<table onclick="alert(2)"><tr><td rowspan="2"><a href="javascript:q">data</a><script>hack</script></td></tr></table>',
        ),
        raw("caption", "One table"),
        raw("reference", "Ref"),
        raw("reference", "Next"),
        raw("list_item", "a"),
        raw("list_item", "b", list_level=1),
        raw("document_index", "Index"),
    ]
    sl = list(parse(d, meta, e, p, [1]))[0][1]
    blocks = sl.blocks
    assert blocks[0].runs[0].href is None and blocks[3].caption[0].text == "One table"
    assert (
        len(blocks[4].items) == 2
        and blocks[4].role == "references"
        and blocks[5].items[0].children
        and blocks[6].role == "toc"
    )
    client = TestClient(create_app(store.root), base_url="http://localhost")
    dom = BeautifulSoup(client.get(f"/read/{meta.doc_id}/full").text, "html.parser")
    assert dom.article.strong.text == "<unsafe>" and not dom.article.find("unsafe")
    assert not dom.article.select("script,[onclick],a[href^=javascript]")
    assert dom.article.td["rowspan"] == "2" and dom.article.math.get_text() == "x+y"
    for el in dom.article.select(".equation, .math-inline, pre,code,.page-marker"):
        assert el["translate"] == "no" and "notranslate" in el["class"]


def test_multiset_and_untrusted(library):
    _, d, meta, e, p = library
    index = ensure(d)
    raw = p.results[0]
    raw.blocks[0].runs = [m.TextRun(text="ex An An")]
    sl = norm.normalize(raw, p.info, meta, index, d / "source.pdf", lambda *_: "crop")
    assert sl.signals.text_recall == 1 and sl.signals.text_precision == pytest.approx(
        2 / 3
    )
    index.states[0] = "unreliable"
    sl = norm.normalize(raw, p.info, meta, index, d / "source.pdf", lambda *_: "crop")
    assert sl.signals.text_recall is None and sl.signals.text_precision is None
    assert confidence(" \n") == "none" and confidence("\ue001\ue002") == "unreliable"


def test_pdfium_discretionary_hyphen_and_panel_caption(library):
    assert norm.words("architec\x02ture") == norm.words("architecture")
    _, d, meta, e, p = library

    def block(label, text):
        return RawBlock(
            label=label, bbox=(0.1, 0.1, 0.7, 0.2), runs=[m.TextRun(text=text)]
        )

    p.results[0].blocks = [
        block("picture", ""),
        block("caption", "(a) Panel"),
        block("caption", "Figure 3."),
        block("text", "with the same feature"),
    ]
    sl = list(parse(d, meta, e, p, [1]))[0][1]
    assert (
        len(sl.blocks) == 2
        and norm.plain(sl.blocks[0].caption) == "(a) Panel Figure 3."
    )
    assert sl.signals.starts_continuation


def test_read_serves_v1_slice_and_leaves_raw_only_page_pending(ready, monkeypatch):
    store, d, meta, e, p = ready
    old_slice = (e / "slices/p0001.json").read_bytes()
    (e / "slices/p0002.json").unlink()
    (d / "textlayer.json").unlink()
    (d / "links.json").unlink()
    monkeypatch.setattr(norm, "VERSION", "web-rebuild")
    dom = TestClient(create_app(store.root), base_url="http://localhost").get(
        f"/read/{meta.doc_id}/full"
    )
    assert dom.status_code == 200 and p.calls == [1, 2]
    assert (e / "slices/p0001.json").read_bytes() == old_slice
    assert not (e / "slices/p0002.json").exists()
    assert not (d / "textlayer.json").exists() and not (d / "links.json").exists()
    assert 'data-slot="p0002:full"' in dom.text


@pytest.mark.parametrize("expr", [r"0.25\times", r"2 \times 3", "0.02", "3.2 + x"])
def test_decimal_equation(expr):
    assert split_math(f"Only ${expr}$ here.") == [
        m.TextRun(text="Only "),
        m.MathRun(latex=expr),
        m.TextRun(text=" here."),
    ]


def test_remote_transport_posts_only_selected_page(library, monkeypatch):
    from io import BytesIO

    import httpx
    from PIL import Image

    from readweb.adapters.pdf.plugins.oxr import OxrParser

    plugin = OxrParser("https://example.test/v1", "test-key")
    seen = []

    def reply(request):
        body = request.read()
        assert (
            b"%PDF-" not in body
            and b"keep_header_footer" in body
            and b"test-key" in body
        )
        image_start = body.index(b"\x89PNG")
        assert Image.open(BytesIO(body[image_start:])).size == (600, 500)
        seen.append(request.url.path)
        if len(seen) == 1:
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "metadata": {"model": "example"},
                        "result": {
                            "outputs": {
                                "json": {
                                    "pages": [
                                        {
                                            "page_size": {"w": 600, "h": 500},
                                            "blocks": [
                                                {
                                                    "type": "Title",
                                                    "bbox": [60, 50, 540, 100],
                                                    "content": "Example",
                                                    "format": "text",
                                                }
                                            ],
                                        }
                                    ]
                                }
                            }
                        },
                    },
                },
            )
        return httpx.Response(429, headers={"Retry-After": "12"})

    plugin.client = httpx.Client(transport=httpx.MockTransport(reply))
    try:
        ok, failed = plugin.parse_pages(FIXTURES / "flow.pdf", [2, 1])
    finally:
        plugin.close()
    assert seen == ["/v1/parse/sync"] * 2
    assert (
        ok.page_num == 2
        and ok.blocks[0].bbox == (0.1, 0.1, 0.9, 0.2)
        and ok.blocks[0].level_hint is None
        and ok.provenance["model"] == "example"
    )
    assert failed.status == "failed" and "429" in failed.error
    assert failed.error_kind == "rate_limited" and failed.retry_after == 12


def test_imported_before_engine_is_ready(tmp_path):
    from readweb.core.store import Store

    d, meta = Store(tmp_path).import_pdf(FIXTURES / "flow.pdf", probe)
    client = TestClient(create_app(tmp_path), base_url="http://localhost")
    res = client.get(f"/read/{meta.doc_id}/full")
    assert (
        res.status_code == 200
        and len(BeautifulSoup(res.text, "html.parser").select(".slice-placeholder"))
        == 2
    )


def test_math_in_sanitized_table(library):
    store, d, meta, e, p = library
    p.results[0].blocks = [
        RawBlock(
            label="table",
            bbox=(0, 0, 1, 1),
            table_html="<table><tr><td>Input $x+y$</td></tr></table>",
        )
    ]
    list(parse(d, meta, e, p, [1]))
    client = TestClient(create_app(store.root), base_url="http://localhost")
    dom = BeautifulSoup(client.get(f"/read/{meta.doc_id}/full").text, "html.parser")
    assert (
        dom.td.select_one(".notranslate[translate=no] math").text == "x+y"
        and dom.td.text == "Input x+y"
    )


def test_same_page_concurrent_requests_use_one_result(library):
    _, d, meta, e, p = library

    def run(_):
        return list(parse(d, meta, e, p, [1]))[0][1]

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, range(4)))
    assert p.calls == [1] and all(sl == results[0] for sl in results)


def test_only_failed_pages_retry(library):
    _, d, meta, e, p = library
    failed = p.results[0].model_copy(update={"status": "failed", "error": "temporary"})
    original = p.results[0]
    p.results[0] = failed
    assert list(parse(d, meta, e, p, [1]))[0][1].status == "failed"
    p.results[0] = original
    assert list(parse(d, meta, e, p, [1]))[0][1].status == "failed"
    assert list(parse(d, meta, e, p, [1], retry=True))[0][1].status == "ok"
    assert list(parse(d, meta, e, p, [1], retry=True))[0][1].status == "ok"
    assert p.calls == [1, 1]


def test_split_math_comma_numbers_and_currency():
    assert split_math("$1, 2, 3$") == [m.MathRun(latex="1, 2, 3")]
    assert split_math("It is $1, 2$ and $x$.") == [
        m.TextRun(text="It is "),
        m.MathRun(latex="1, 2"),
        m.TextRun(text=" and "),
        m.MathRun(latex="x"),
        m.TextRun(text="."),
    ]
    assert split_math(r"Takes $10\text{ ms}$ total.") == [
        m.TextRun(text="Takes "),
        m.MathRun(latex=r"10\text{ ms}"),
        m.TextRun(text=" total."),
    ]
    assert split_math("Range $5-$10 only.") == [m.TextRun(text="Range $5-$10 only.")]
    assert split_math("$x$ costs $5.") == [
        m.MathRun(latex="x"),
        m.TextRun(text=" costs $5."),
    ]


def test_oxr_degenerate_bbox_degrades_single_block():
    from readweb.adapters.pdf.plugins.oxr import decode

    blocks = decode(
        {
            "code": 0,
            "data": {
                "result": {
                    "outputs": {
                        "json": {
                            "pages": [
                                {
                                    "page_size": {"w": 100, "h": 200},
                                    "blocks": [
                                        {
                                            "type": "Text",
                                            "bbox": [50, 20, 50, 40],
                                            "content": "zero width",
                                        },
                                        {
                                            "type": "Text",
                                            "bbox": [10, 50, 90, 100],
                                            "content": "valid text",
                                        },
                                    ],
                                }
                            ]
                        }
                    }
                }
            },
        }
    )
    assert blocks[0].label == m.RawLabel.UNKNOWN and blocks[0].bbox == (0, 0, 1, 1)
    assert blocks[1].label == m.RawLabel.TEXT and blocks[1].runs[0].text == "valid text"


def test_dot_leaders_vs_vlm_dot_collapse_and_margin_stamps(library):
    _, d, meta, _, p = library
    index = ensure(d)
    # Normal bounded TOC dot leader or long dots with page-number recovery must NOT degrade;
    # unrecovered dot collapse running to end of block MUST degrade.
    assert not norm._is_repetition_loop("1 Summary of power laws . . . . . . . . 4")
    assert not norm._is_repetition_loop("1 Summary" + " ." * 70 + " 4")
    assert norm._is_repetition_loop("1 Summary" + " ." * 70)
    # Compound \x02 splits while soft hyphen \x02 joins; letter-digit boundary & detached accents normalize.
    assert norm.words("sample\x02efficient", {"sample-efficient"}) == norm.words(
        "sample-efficient"
    )
    assert norm.words("efficiently6 103and") == norm.words("efficiently 6 103 and")
    assert norm.words("G\u00b4acs Vit\u00b4anyi na\u00a8\u0131ve") == norm.words(
        "Gacs Vitanyi naive"
    )
    # English words made of Roman numeral letters must not match page-number exemption.
    assert not norm._PAGE_NUM_RE.fullmatch("mid")
    assert not norm._PAGE_NUM_RE.fullmatch("dim")
    assert not norm._PAGE_NUM_RE.fullmatch("civil")
    assert norm._PAGE_NUM_RE.fullmatch("xiv") and norm._PAGE_NUM_RE.fullmatch("42")
    # Math symbol extraction keeps Greek & visible ops and glued compounds.
    sym = norm._math_symbol_tokens(r"\alpha_N + C_{\min} + d_{\text{model}}")
    assert {"αn", "cmin", "dmodel"}.issubset(sym)

    # Vertical left-margin arXiv stamp and standalone bottom page number do not trigger suspect_dropped.
    raw = p.results[0].model_copy(deep=True)
    raw.blocks.extend(
        [
            RawBlock(
                label=m.RawLabel.PAGE_HEADER,
                bbox=(0.02, 0.25, 0.06, 0.72),
                runs=[m.TextRun(text="arXiv:2103.14030v2 [cs.CV] 17 Aug 2021")],
            ),
            RawBlock(
                label=m.RawLabel.PAGE_FOOTER,
                bbox=(0.49, 0.895, 0.51, 0.912),
                runs=[m.TextRun(text="5")],
            ),
        ]
    )
    sl = norm.normalize(raw, p.info, meta, index, d / "source.pdf", lambda *_: "crop")
    assert not sl.signals.suspect_dropped


def test_page_region_on_rotated_cropbox():
    from readweb.adapters.pdf.adapter import page_region

    source = FIXTURES / "rotated.pdf"
    with (
        PDF_GATE.acquire(),
        pdf.PdfDocument(source) as pdfdoc,
        closing(pdfdoc[0]) as page,
    ):
        vis = visible_bbox(page, (70, 90, 110, 120))
        back = page_region(page, vis)
    assert back == pytest.approx((70, 90, 110, 120), abs=0.2)


def test_equation_tag_aligned_and_fallback_crop_and_missing_info(library):
    store, d, meta, e, p = library
    p.results[0].blocks = [
        RawBlock(
            label=m.RawLabel.FORMULA,
            bbox=(0.1, 0.2, 0.9, 0.4),
            latex=r"\begin{aligned}a&=b\\c&=d\end{aligned}\tag{1}",
        ),
        RawBlock(
            label=m.RawLabel.FORMULA,
            bbox=(0.1, 0.5, 0.9, 0.7),
            latex=r"\invalid_command_that_fails{",
        ),
    ]
    sl = list(parse(d, meta, e, p, [1]))[0][1]
    assert sl.blocks[0].tag == "(1)" and sl.blocks[0].crop is None
    assert not list((e / "crops").glob("*.webp"))

    client = TestClient(create_app(store.root), base_url="http://localhost")
    res = client.get(f"/read/{meta.doc_id}/full")
    assert res.status_code == 200
    dom = BeautifulSoup(res.text, "html.parser")
    eqs = dom.select("figure.equation")
    assert len(eqs) == 2
    assert eqs[0].select_one("math") is not None
    assert eqs[0].select_one(".eq-tag").text == "(1)"
    # Second invalid equation falls back to on-demand /block/ crop image (not raw source code).
    fallback_img = eqs[1].select_one("img")
    assert fallback_img and "/block/" in fallback_img["src"]
    assert client.get(fallback_img["src"]).status_code == 200

    # Missing info.json must degrade gracefully instead of 500.
    (e / "info.json").unlink()
    assert client.get(f"/read/{meta.doc_id}/full").status_code == 200


def test_score_formulas_normalization():
    import sys

    sys.path.insert(0, str(FIXTURES.parents[1]))
    from scripts.score_formulas import tokens

    # Trailing (x) must never be stripped as an equation number.
    assert tokens(r"K\left( y\right) \leq K\left( x\right)") == tokens(r"K(y)\leq K(x)")
    assert tokens(r"S_{\rm min}") == tokens(r"S_{\min}")
    assert tokens(r"d_{{\rm model}}") == tokens(r"d_{\text{model}}")
    assert tokens(r"B_{\ast}") == tokens(r"B_{*}")
    assert tokens(r"\mathbf{z}") != tokens(r"z")
    assert tokens(r"lrate = \dmodel^{-0.5}", {"dmodel": r"d_{\text{model}}"}) == tokens(
        r"lrate = d_{model}^{-0.5}"
    )


@pytest.mark.parametrize(
    "kind,title",
    [
        ("chapter", "First"),
        ("full", "全文"),
        ("pages", "第 1–2 页"),
        ("frontmatter", "前置页"),
    ],
)
def test_chapter_label_uses_the_correct_language_without_adding_a_heading(
    library, kind, title
):
    from readweb.renderer.render import chapter_html

    _, directory, meta, _, _ = library
    chapter = meta.chapters[0].model_copy(update={"kind": kind, "title": title})
    meta.chapter_languages[chapter.slug] = "en"
    html = chapter_html(directory, meta, chapter, workbench=True)
    doc = BeautifulSoup(html, "html5lib")
    label = doc.select_one(".chapter-heading > p.chapter-title")
    assert label and label.text == title and not doc.select_one(".chapter-heading h1")
    if kind == "chapter":
        assert doc.html["lang"] == "en"
        assert not label.has_attr("lang") and not label.has_attr("translate")
        assert "notranslate" not in label["class"]
    else:
        assert label["lang"] == "zh-CN" and label["translate"] == "no"
        assert "notranslate" in label["class"]


@pytest.mark.parametrize(
    "language,show_hint", [("en", True), ("zh", False), ("ZH-Hant", False)]
)
def test_translation_hint_only_for_non_chinese_pending_chapters(
    library, language, show_hint
):
    from readweb.renderer.render import chapter_html

    _, directory, meta, engine, plugin = library
    chapter = meta.chapters[0]
    meta.chapter_languages[chapter.slug] = language

    def render():
        html = chapter_html(directory, meta, chapter, workbench=True)
        return BeautifulSoup(html, "html5lib")

    cold = render()
    assert cold.select_one("article [data-slot]")
    hint = cold.select_one(".chapter-heading small")
    assert bool(hint) == show_hint
    if hint:
        assert hint["lang"] == "zh-CN" and hint["translate"] == "no"
        assert "notranslate" in hint["class"]
    list(parse(directory, meta, engine, plugin, [1, 2]))
    warm = render()
    assert not warm.select_one("article [data-slot]")
    assert not warm.select_one(".chapter-heading small")
