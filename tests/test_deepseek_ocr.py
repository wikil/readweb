"""Offline OCR wire contracts and synthetic layout fixtures."""

import asyncio
import json
from io import BytesIO

import httpx
import pytest
from bs4 import BeautifulSoup
from conftest import FIXTURES
from phase2_replay import result
from PIL import Image

from readweb.adapters.pdf.plugins import oxr
from readweb.adapters.pdf.plugins.deepseek_ocr import DeepSeekOcrParser, decode
from readweb.adapters.pdf.plugins.oxr import OxrParser
from readweb.adapters.pdf.plugins.remote import RemoteError, _retry_after
from readweb.adapters.pdf.textlayer import TextLayerIndex
from readweb.core.inline import (
    normalize_math_delimiters,
    split_math,
    strip_display_math,
)
from readweb.core.models import MathRun, TextRun
from readweb.core.models import RawLabel as L
from readweb.pipeline.normalize import normalize, plain
from readweb.renderer.render import table_html

PDF = FIXTURES / "flow.pdf"


def marked(label, content="", box="[[10,20,900,800]]"):
    return f"<｜ref｜>{label}<｜/ref｜><｜box｜>{box}<｜/box｜> {content}\n"


def success(**kwargs):
    return dict(
        id="sample",
        pages=[
            {"text": marked("text", r"Use \( x \)"), "finish_reason": "stop", **kwargs}
        ],
        usage={"input_tokens": 25, "output_tokens": 12},
    )


def test_sync_async_and_connection_probes(monkeypatch):
    calls = []

    def reply(request):
        body = request.read()
        assert b"%PDF" not in body
        size = Image.open(BytesIO(body[body.index(b"\x89PNG") :])).size
        calls.append((request.url.path, size))
        if request.url.path.endswith("/parse/sync"):
            return httpx.Response(200, json={"code": 0})
        assert request.headers.get("Authorization") == "Bearer synthetic"
        assert body.count(b"Content-Disposition:") == 2
        assert b'name="purpose"' in body and b"rich_layout_recognition" in body
        assert b'name="file"; filename="page.png"' in body and b"image/png" in body
        return httpx.Response(200, content="\n \n" + json.dumps(success()))

    def mock(cls):
        def create(**kwargs):
            assert kwargs["follow_redirects"] is kwargs["trust_env"] is False
            return cls(transport=httpx.MockTransport(reply), **kwargs)

        return create

    monkeypatch.setattr(httpx, "Client", mock(httpx.Client))
    monkeypatch.setattr(httpx, "AsyncClient", mock(httpx.AsyncClient))
    parser = DeepSeekOcrParser("https://ocr.example/", "synthetic")
    assert parser.timeout.read == 190 and parser.timeout.connect == 10
    try:
        sync = parser.parse_page(PDF, 2)
        other = asyncio.run(parser.parse_async(PDF, 2))
        assert sync.status == other.status == "ok" and sync.blocks == other.blocks
        assert sync.provenance == dict(
            engine_version="1",
            purpose="rich_layout_recognition",
            request_id="sample",
            input_tokens="25",
            output_tokens="12",
        )
        assert sync.blocks[0].runs[-1] == MathRun(latex="x")
        assert parser.test_connection()[0] and OxrParser().test_connection()[0]
        assert calls == [("/v1/tools/ocr", (600, 500))] * 2 + [
            ("/v1/tools/ocr", (128, 80)),
            ("/api/v1/parse/sync", (128, 80)),
        ]
    finally:
        parser.close()


@pytest.mark.parametrize(
    "status,kind",
    [
        (401, "config"),
        (402, "config"),
        (403, "config"),
        (429, "rate_limited"),
        (408, "transient"),
        (500, "transient"),
        (503, "transient"),
        (504, "transient"),
        (400, "fatal"),
        (413, "fatal"),
        (302, "fatal"),
        (None, "transient"),
    ],
)
def test_http_errors(status, kind):
    def respond(request):
        if not status:
            raise httpx.ReadTimeout("private error")
        return httpx.Response(
            status,
            headers={"Retry-After": "19", "Location": "https://other.example"},
            text="private error",
        )

    p = DeepSeekOcrParser(api_key="synthetic")
    with httpx.Client(transport=httpx.MockTransport(respond)) as p.client:
        page = p.parse_page(PDF, 1)
    assert page.status == "failed" and page.error_kind == kind
    assert "private" not in page.error
    assert page.retry_after == (19 if status == 429 else None)


@pytest.mark.parametrize(
    "payload,kind",
    [
        *[
            ({**success(), "error": {"message": msg}}, "transient")
            for msg in (
                "temporarily unavailable",
                "Internal Server Error",
                "gateway_timeout_error",
                "did not finish",
            )
        ],
        ({"error": {"message": "password protected"}}, "fatal"),
        (success(finish_reason="length"), "fatal"),
        ({"pages": [{"text": "partial"}]}, "fatal"),
        ({"pages": [{}, {}]}, "fatal"),
        ({"pages": []}, "fatal"),
        ([], "fatal"),
    ],
)
def test_bad_success_responses(payload, kind):
    p = DeepSeekOcrParser(api_key="synthetic")
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    ) as p.client:
        page = p.parse_page(PDF, 1)
    assert page.status == "failed" and page.error_kind == kind and not page.blocks
    if payload == success(finish_reason="length"):
        assert page.error == "OCR output truncated (finish_reason=length)"


@pytest.mark.parametrize(
    "box",
    [
        "[]",
        "null",
        "bad",
        "[[1,1,0,1]]",
        "[[0,0,4,5],[0,1]]",
        "[[1,1,NaN,3]]",
        "[[1200,0,1300,5]]",
    ],
)
def test_malformed_box_or_orphan_never_silently_dropped(box):
    for text in (
        marked("text", "x", box),
        "orphan",
        "junk" + marked("text", "x"),
        marked("text", "x") + "<|ref|>missing box",
    ):
        assert any(
            b.label == L.UNKNOWN and b.bbox == (0, 0, 1, 1) for b in decode(text)
        )


def test_block_mapping_and_envelope():
    blocks = decode(
        marked("title", "Title", "[[-1,10,300,100],[400,250,1200,900]]").replace(
            "｜", "|"
        )
        + marked("table", "<table><tr><td><eq> x_i </eq></td></tr></table>")
        + marked("equation", r"\[a+b \tag {2}\]")
        + marked("code", r"print('\( x \)')")
        + marked("other", "?")
    )
    assert blocks[0].bbox == (0, 0.01, 1, 0.9) and blocks[0].level_hint is None
    assert blocks[1].table_html == "<table><tr><td>$x_i$</td></tr></table>"
    assert blocks[2].latex == r"a+b \tag{2}"
    assert blocks[3].code_text == r"print('\( x \)')"
    assert blocks[4].label == L.UNKNOWN and blocks[4].bbox == (0.01, 0.02, 0.9, 0.8)
    labels = "sub_title section_header image figure image_caption table_caption formula list_item page_footnote footnote page_header page_footer page_number reference"
    assert [
        b.label for b in decode("".join(marked(x, "x") for x in labels.split()))
    ] == [
        L.SECTION_HEADER,
        L.SECTION_HEADER,
        L.PICTURE,
        L.PICTURE,
        L.CAPTION,
        L.CAPTION,
        L.FORMULA,
        L.LIST_ITEM,
        L.FOOTNOTE,
        L.FOOTNOTE,
        L.PAGE_HEADER,
        L.PAGE_FOOTER,
        L.PAGE_FOOTER,
        L.REFERENCE,
    ]


@pytest.mark.parametrize(
    "value",
    [
        "Use $HOME and $PATH",
        "Costs $5M and $10M",
        "Pay 5$ and 10$",
        "$A and $B",
        "$ x $next",
        "$ x $2",
        "`$ x $`",
        "``$ x $``",
        "$5 and $10",
        "costs $ 5 or $ 10",
        "$5-$10",
        "$ 5, $ 10",
        "$ 1,000.20 and $ 5",
        r"\$ 10",
        r"\\( x \\)",
        "$   $",
        "$ x\n\ny $",
    ],
)
def test_ambiguous_delimiters(value):
    assert normalize_math_delimiters(value) == value
    assert split_math(value) == [TextRun(text=value)]


def test_math_dialects():
    text = r"\( x \) and $ d_k $ and <eq> z </eq>"
    assert normalize_math_delimiters(text) == r"$x$ and $d_k$ and <eq> z </eq>"
    assert (
        normalize_math_delimiters(text, convert_eq_tags=True)
        == r"$x$ and $d_k$ and $z$"
    )
    assert strip_display_math(r"$$ a \tag  {1} $$") == r"a \tag{1}"


@pytest.mark.parametrize("order", ["LabRM", "LRabM", "aLbRM", "LaMbR"])
def test_panel_caption_orders(library, order):
    parts = {
        "L": marked("image", box="[[120,100,400,350]]"),
        "R": marked("image", box="[[600,120,880,370]]"),
        "a": marked("image_caption", "Left", "[[100,70,420,95]]"),
        "b": marked("image_caption", "Right", "[[620,70,860,95]]"),
        "M": marked("image_caption", "Figure 2", "[[90,400,900,430]]"),
    }
    blocks = normalize_marked(library, "".join(parts[c] for c in order))
    assert [plain(b.caption) for b in blocks] == ["Left", "Right Figure 2"]


def normalize_marked(library, text):
    _, directory, meta, _, plugin = library
    raw = result(1, "")
    raw.blocks = decode(text)
    return normalize(
        raw,
        plugin.info,
        meta,
        TextLayerIndex(states=["none"], repeated=set(), compounds=set()),
        directory / "source.pdf",
        lambda name, _: name,
    ).blocks


def test_trailing_orphan_preserves_valid_block():
    for text in (
        marked("image") + "unboxed tail",
        marked("text", "valid") + "<|ref|>broken",
    ):
        original, fallback = decode(text)
        assert original.label in {L.PICTURE, L.TEXT}
        assert fallback.label == L.UNKNOWN and fallback.bbox == (0, 0, 1, 1)


@pytest.mark.parametrize("suffix", ["", "k", "K", "M", "B", "T"])
def test_price_does_not_consume_next_formula(suffix):
    prefix = f"Costs $5{suffix}, and "
    text = normalize_math_delimiters(prefix + "$ x $ is 10.")
    assert text == prefix + "$x$ is 10."
    assert split_math(text) == [
        TextRun(text=prefix),
        MathRun(latex="x"),
        TextRun(text=" is 10."),
    ]


@pytest.mark.parametrize(
    "expr", [r"\( \text{$5} \)", r"<eq>\text{$5}</eq>", r"\( \text{\$5} \)"]
)
def test_protect_nested_dollar(expr):
    text = normalize_math_delimiters(r"\( x \) and " + expr, convert_eq_tags=True)
    assert text == r"$x$ and $\text{\$5}$"
    assert split_math(text) == [
        MathRun(latex="x"),
        TextRun(text=" and "),
        MathRun(latex=r"\text{\$5}"),
    ]


@pytest.mark.parametrize(
    "source,expected",
    [
        (
            "We call ``attention'' the mechanism $d_k$ and ``heads'' the projections $W_Q$.",
            ["d_k", "W_Q"],
        ),
        (
            r"We call ``attention'' the mechanism \( x \) and ``heads'' the projections $ y $.",
            ["x", "y"],
        ),
        ("He said `hello' and then $x = 1$ and `world'.", ["x = 1"]),
        ("Open `example\n\nNext $x$ paragraph`.", ["x"]),
    ],
)
def test_quotes_and_paragraph_breaks_do_not_hide_math(source, expected):
    runs = split_math(normalize_math_delimiters(source))
    assert [run.latex for run in runs if isinstance(run, MathRun)] == expected


def test_code_and_real_math_do_not_share_delimiters():
    prefix = r"`$ x $ and \( y \) and $z$` then "
    text = normalize_math_delimiters(prefix + "$ a $")
    assert text == prefix + "$a$"
    assert split_math(text) == [TextRun(text=prefix), MathRun(latex="a")]


@pytest.mark.parametrize(
    "expr,expected",
    [
        ("<eq>x<y</eq>", "x<y"),
        ("<eq>a<b and c>d</eq>", "a<bandc>d"),
        (r"\( x<y \)", "x<y"),
        ("<eq>x&lt;y</eq>", "x<y"),
        (r"\( a&gt;b \)", "a>b"),
    ],
)
def test_table_math_survives_sanitizer_and_renderer(library, expr, expected):
    table = f"<table><tr><td>{expr}</td></tr></table>"
    (block,) = normalize_marked(library, marked("table", table))
    assert block.type == "table" and "&amp;lt;" not in block.table_html
    dom = BeautifulSoup(str(table_html(block.table_html)), "html.parser")
    math = dom.select_one("td math")
    assert math and math.get_text() == expected and not dom.select(".math-error")


def test_table_formula_ampersand_is_encoded_once(library):
    (block,) = normalize_marked(
        library, marked("table", "<table><tr><td><eq>x&y&amp;z</eq></td></tr></table>")
    )
    assert "$x&amp;y&amp;z$" in block.table_html


@pytest.mark.parametrize("upper", ["table", "image"])
def test_panels_do_not_steal_above_caption(library, upper):
    text = (
        marked(
            upper,
            "<table><tr><td>x</td></tr></table>" if upper == "table" else "",
            "[[100,50,900,250]]",
        )
        + marked(upper + "_caption", "Previous", "[[120,260,420,290]]")
        + marked("image", box="[[100,400,450,650]]")
        + marked("image", box="[[550,400,900,650]]")
        + marked("image_caption", "Main", "[[110,660,880,690]]")
    )
    blocks = normalize_marked(library, text)
    assert [plain(b.caption) for b in blocks] == ["Previous", "", "Main"]


def test_multiple_panel_rows_respect_nearest_neighbors(library):
    text = (
        marked("image", box="[[100,100,450,280]]")
        + marked("image", box="[[550,100,900,280]]")
        + marked("image_caption", "Upper left", "[[120,285,420,305]]")
        + marked("image_caption", "Upper main", "[[100,310,900,325]]")
        + marked("image_caption", "Lower left", "[[120,340,420,365]]")
        + marked("image", box="[[100,370,450,570]]")
        + marked("image", box="[[550,370,900,570]]")
        + marked("image_caption", "Lower main", "[[100,580,900,610]]")
        + marked("table_caption", "Table", "[[120,620,420,640]]")
        + marked("table", "<table><tr><td>x</td></tr></table>", "[[100,650,900,780]]")
    )
    assert [plain(b.caption) for b in normalize_marked(library, text)] == [
        "Upper left",
        "Upper main",
        "Lower left",
        "Lower main",
        "Table",
    ]


def test_distant_caption_stays_a_paragraph(library):
    text = (
        marked("image_caption", "Unrelated", "[[100,10,320,60]]")
        + marked("image", box="[[100,400,450,650]]")
        + marked("image", box="[[550,400,900,650]]")
        + marked("image_caption", "Distant", "[[100,900,900,930]]")
    )
    before, left, right, after = normalize_marked(library, text)
    assert not left.caption and not right.caption
    assert [plain(b.runs) for b in (before, after)] == ["Unrelated", "Distant"]


def test_defensive_response_decoding():
    parser = DeepSeekOcrParser()
    assert parser._decode({**success(), "error": None})["blocks"]
    for value in (None, [], {}):
        with pytest.raises(RemoteError):
            parser._decode(success(text=value))
        with pytest.raises(RemoteError):
            oxr.decode(value)
    first, second = decode(marked("text", "a", "[]") + marked("text", "b", "[]"))
    assert first is not second
    assert _retry_after("  22  ") == 22


def test_probe_short_timeout_and_safe_errors(monkeypatch):
    real_client = httpx.Client
    calls = []

    def mock(**kwargs):
        calls.append(kwargs["timeout"].read)
        return real_client(
            **kwargs,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json=[])),
        )

    monkeypatch.setattr(httpx, "Client", mock)
    for plugin in (DeepSeekOcrParser(api_key="synthetic"), OxrParser()):
        assert not plugin.test_connection()[0]
    assert calls == [25, 25]
    assert not DeepSeekOcrParser().test_connection()[0]
    for exc in (KeyError, TypeError):

        def fail(exc=exc):
            raise exc("private")

        monkeypatch.setattr(plugin, "_request", fail)
        ok, message = plugin.test_connection()
        assert not ok and "private" not in message
