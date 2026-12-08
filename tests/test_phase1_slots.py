import random
import socket

import html5lib
import pytest

from readweb.adapters.pdf.textlayer import TextLayerIndex
from readweb.core import models as m
from readweb.core.store import Store, write_model
from readweb.pipeline.normalize import signals
from readweb.renderer.flow import SegmentSlot, assemble_slots, compute_slot_diff
from readweb.renderer.render import chapter_html, item_renderer


def block(page, number, text="", kind="paragraph", **fields):
    key = f"p{page:04}-b{number:02}"
    attrs = {"page": page, "id": key, "bbox": (0.1, 0.2, 0.8, 0.6)}
    if kind == "figure":
        return m.FigureBlock(type=kind, crop=f"{key}.webp", **attrs)
    runs = [m.TextRun(text=text, **fields)]
    if kind == "heading":
        return m.HeadingBlock(type=kind, level=2, runs=runs, **attrs)
    if kind == "footnote":
        return m.FootnoteBlock(type=kind, runs=runs, **attrs)
    return m.ParagraphBlock(type=kind, runs=runs, **attrs)


def ready(page, *blocks, error=None):
    return m.Slice(
        index=page,
        normalizer_version="8",
        engine="fixture",
        engine_version="1",
        config_hash="12345678",
        status="failed" if error else "ok",
        error_kind=error,
        blocks=list(blocks),
        signals=signals(blocks, 1, 1, False),
    )


def article(fragment):
    return html5lib.parse(fragment, treebuilder="dom").getElementsByTagName("article")[
        0
    ]


def xml_nodes(parent):
    return [n.toxml() for n in parent.childNodes]


def slot_id(node):
    return node.getAttribute("data-slot") if node.nodeType == node.ELEMENT_NODE else ""


def apply_diff(dom, diff):
    for batch in diff:
        children = list(dom.childNodes)
        start = next(
            i
            for i, node in enumerate(children)
            if slot_id(node) == batch.replace_slots[0]
        )
        targets = children[start : start + len(batch.replace_slots)]
        assert [slot_id(n) for n in targets] == batch.replace_slots
        assert all(
            n.tagName == "section"
            and "slice-placeholder" in n.getAttribute("class").split()
            for n in targets
        )
        fragment = html5lib.parseFragment(batch.html, treebuilder="dom")
        for node in list(fragment.childNodes):
            dom.insertBefore(node, targets[0])
        for node in targets:
            dom.removeChild(node)


def text_content(node):
    if node.nodeType == node.TEXT_NODE:
        return node.data
    return "".join(text_content(child) for child in node.childNodes)


def validate_dom(dom):
    for el in dom.getElementsByTagName("section"):
        assert "slice-placeholder" in el.getAttribute("class").split()
        assert (
            "notranslate" in el.getAttribute("class").split()
            and el.getAttribute("translate") == "no"
        )
        assert el.getAttribute("aria-label") == el.getAttribute("data-state-label")
        assert text_content(el) == ""
    ids = [
        el.getAttribute("id")
        for el in dom.getElementsByTagName("*")
        if el.getAttribute("id").startswith("page-")
    ]
    assert sorted(ids) == sorted(f"page-{n}" for n in range(1, 15))


@pytest.mark.parametrize(
    "split_heading", [True, False], ids=["shared-split", "shared-fallback"]
)
def test_html5lib_monotonic_and_confluent_across_64_orders(
    tmp_path, split_heading, monkeypatch
):
    def fail_network(*args, **kwargs):
        pytest.fail("DOM confluence tests must run offline")

    monkeypatch.setattr(socket.socket, "connect", fail_network)
    primary = m.EngineInfo(
        name="base", version="1", compat_version="1", config_hash="12345678"
    )
    other = m.EngineInfo(
        name="alternate",
        version="1",
        compat_version="1",
        config_hash="aabbccdd",
        supports_ocr=True,
    )
    ch = m.Chapter(
        slug="first", kind="chapter", title="First", start_page=1, end_page=14
    )
    next_ch = m.Chapter(
        slug="next",
        kind="chapter",
        title="Next",
        start_heading="Next",
        start_page=14,
        end_page=15,
    )
    meta = m.DocumentMeta(
        doc_id="0123456789ab",
        sha256="0" * 64,
        title="Synthetic chapter",
        page_count=15,
        toc=[],
        chapters=[ch, next_ch],
        chaptering="toc-l1@1",
        pages=[m.PageInfo(index=n, width_pt=612, height_pt=792) for n in range(1, 16)],
    )
    states = ["ok"] * 15
    states[9] = states[11] = "none"
    index = TextLayerIndex(
        states=states,
        repeated=set(),
        compounds=set(),
        chapter_languages={ch.slug: "en", next_ch.slug: "en"},
    )
    slices = {
        1: ready(
            1,
            block(1, 1, "First", "heading"),
            block(1, 2, "The starting text"),
            block(1, 3, kind="figure"),
        ),
        2: ready(
            2,
            block(2, 1, kind="figure"),
            block(2, 2, "then completes."),
            block(
                2,
                3,
                "Between the two pending boundaries.",
                pdf_target=m.PdfLinkTarget(page=14, y=0.24),
            ),
            block(2, 4, "Another sentence"),
            block(2, 5, "Trailing note.", "footnote"),
        ),
        3: ready(3, block(3, 1, kind="figure")),
        4: ready(4, block(4, 1, kind="figure"), block(4, 2, "which continues")),
        5: ready(5, block(5, 1, "across three pages")),
        6: ready(6, block(6, 1, "until it ends.")),
        7: ready(7, block(7, 1, "A tail beside a failed page")),
        8: ready(8, error="fatal"),
        9: ready(
            9,
            block(9, 1, "starts after the failure."),
            block(9, 2, "A tail beside a scan"),
        ),
        11: ready(11, block(11, 1, "follows the scan.")),
        12: ready(12, block(12, 1, "OCR recovers this page.")),
        13: ready(13, block(13, 1, "Independent page."), block(13, 2, kind="figure")),
        14: ready(
            14,
            block(14, 1, "A final paragraph."),
            block(14, 2, "Next" if split_heading else "Unknown", "heading"),
            block(14, 3, "Next chapter contents."),
        ),
    }
    overrides = {2: other.namespace, 4: other.namespace, 12: other.namespace}
    ns = {n: overrides.get(n, primary.namespace) for n in range(1, 16)}
    ocr = {n: namespace == other.namespace for n, namespace in ns.items()}
    Store.update_state(
        tmp_path,
        lambda state: state.model_copy(
            update={
                "active_engine": primary.namespace,
                "page_overrides": overrides,
            }
        ),
    )
    for info in [primary, other]:
        write_model(tmp_path / "engines" / info.namespace / "info.json", info)
    for n, sl in slices.items():
        write_model(tmp_path / "engines" / ns[n] / "slices" / f"p{n:04}.json", sl)
    write_model(tmp_path / "textlayer.json", index)
    expected = article(chapter_html(tmp_path, meta, ch))
    assert f"/read/{meta.doc_id}/@p14?y=0.240" in expected.toxml()
    assert ("A final paragraph." in expected.toxml()) is split_heading
    next_html = chapter_html(tmp_path, meta, next_ch)
    assert "Next chapter contents." in next_html
    assert ("A final paragraph." in next_html) is not split_heading
    assert "Next chapter contents." not in expected.toxml()
    assert (
        f"/assets/{meta.doc_id}/{other.namespace}/crops/p0002-b01.webp?v="
        in expected.toxml()
    )
    assert (
        f"/assets/{meta.doc_id}/{primary.namespace}/crops/p0003-b01.webp?v="
        in expected.toxml()
    )

    # The page-2 middle is available while both boundary fragments are still pending.
    dual = assemble_slots(meta, ch, {2: slices[2]}, index, ns, ocr)
    ids = {i.id for i in dual if isinstance(i, SegmentSlot)}
    assert {"p0002:head", "p0002:tail"} <= ids
    render_dual = item_renderer(meta, ch, {2: slices[2]}, index, ns)
    assert f"/assets/{meta.doc_id}/{other.namespace}/held/p0002-b02?v=" in "".join(
        render_dual(i) for i in dual
    )
    assert "p0002-b03" in [
        getattr(i.parts[0], "id", "")
        for i in dual
        if hasattr(i, "parts") and not isinstance(i, SegmentSlot)
    ]
    transient = assemble_slots(
        meta, ch, {7: slices[7], 8: ready(8, error="transient")}, index, ns, ocr
    )
    assert {"p0007:hold", "p0008:full"} <= {
        i.id for i in transient if isinstance(i, SegmentSlot)
    }
    terminal = assemble_slots(meta, ch, {7: slices[7], 8: slices[8]}, index, ns, ocr)
    assert "p0007:hold" not in {i.id for i in terminal if isinstance(i, SegmentSlot)}

    rng = random.Random(93)
    forward = list(slices)
    orders = {tuple(forward), tuple(reversed(forward))}
    while len(orders) < 64:
        orders.add(tuple(rng.sample(forward, len(forward))))
    for order in sorted(orders):
        arrivals = {}
        previous = assemble_slots(meta, ch, arrivals, index, ns, ocr)
        render = item_renderer(meta, ch, arrivals, index, ns)
        dom = article("<article>" + "".join(render(i) for i in previous) + "</article>")
        validate_dom(dom)
        for n in order:
            for sl in (
                [ready(n, error="transient"), slices[n]] if n in {3, 8} else [slices[n]]
            ):
                prior_finalized = [
                    (node, node.toxml()) for node in dom.childNodes if not slot_id(node)
                ]
                arrivals[n] = sl
                current = assemble_slots(meta, ch, arrivals, index, ns, ocr)
                render = item_renderer(meta, ch, arrivals, index, ns)
                diff = compute_slot_diff(previous, current, render)
                apply_diff(dom, diff)
                observed = [
                    node
                    for node in dom.childNodes
                    if any(node is p for p, _ in prior_finalized)
                ]
                assert [(id(node), node.toxml()) for node in observed] == [
                    (id(node), xml) for node, xml in prior_finalized
                ], (order, n)
                cold = article(
                    "<article>" + "".join(render(i) for i in current) + "</article>"
                )
                assert xml_nodes(dom) == xml_nodes(cold), (order, n)
                validate_dom(dom)
                previous = current
        assert not any(slot_id(node) for node in dom.childNodes)
        assert xml_nodes(dom) == xml_nodes(expected)
    print(f"{64} arrival orders, {64 * (len(slices) + 2)} transitions, zero network")
