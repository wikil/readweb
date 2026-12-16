import re
from functools import lru_cache
from hashlib import sha256
from html import unescape
from itertools import groupby
from pathlib import Path
from xml.etree import ElementTree as ET

from jinja2 import Environment, PackageLoader, select_autoescape
from latex2mathml.converter import convert
from markupsafe import Markup, escape

from readweb.adapters.pdf.textlayer import language_for_chapter
from readweb.adapters.pdf.textlayer import load as load_textlayer
from readweb.core import models as m
from readweb.core.inline import safe_href, split_math
from readweb.core.store import Store, load_ready_slice
from readweb.pipeline.normalize import (
    VERSION,
    all_entries,
    flagged,
    heading_matches,
    plain,
)

from .flow import (
    Marker,
    PageCard,
    Paragraph,
    SegmentSlot,
    Warning,
    assemble_slots,
    join_runs,
    page_chapters,
)

env = Environment(
    loader=PackageLoader("readweb.renderer", "templates"),
    autoescape=select_autoescape(),
)


_ENV_REWRITES = (
    (
        re.compile(
            r"\\begin\{(?:aligned|align\*?)\}(.*?)\\end\{(?:aligned|align\*?)\}",
            re.DOTALL,
        ),
        r"\\begin{array}{rl}\1\\end{array}",
    ),
    (
        re.compile(
            r"\\begin\{(?:gathered|gather\*?)\}(.*?)\\end\{(?:gathered|gather\*?)\}",
            re.DOTALL,
        ),
        r"\\begin{array}{c}\1\\end{array}",
    ),
)


def _preprocess_latex(latex: str) -> str:
    text = latex
    for pattern, repl in _ENV_REWRITES:
        text = pattern.sub(repl, text)
    return text


@lru_cache(maxsize=2048)
def math_html(latex: str, display: bool = False):
    try:
        if len(latex) > 8192:
            raise ValueError("formula too large")
        root = ET.fromstring(
            convert(_preprocess_latex(latex), display="block" if display else "inline")
        )
        # Rebuild only inert presentation MathML. Converter output may include user-defined links, styles or markup.
        tags = set(
            [
                "math",
                "mrow",
                "mi",
                "mn",
                "mo",
                "mtext",
                "mspace",
                "ms",
                "mfrac",
                "msqrt",
                "mroot",
                "mstyle",
                "merror",
                "mpadded",
                "mphantom",
                "mfenced",
                "menclose",
                "msub",
                "msup",
                "msubsup",
                "munder",
                "mover",
                "munderover",
                "mmultiscripts",
                "mprescripts",
                "none",
                "mtable",
                "mtr",
                "mtd",
                "maligngroup",
                "malignmark",
            ]
        )
        attrs = set(
            [
                "display",
                "mathvariant",
                "stretchy",
                "fence",
                "separator",
                "accent",
                "accentunder",
                "lspace",
                "rspace",
                "linethickness",
                "notation",
                "columnalign",
                "rowalign",
                "columnspacing",
                "rowspacing",
                "scriptlevel",
                "displaystyle",
                "width",
                "height",
                "depth",
            ]
        )
        for node in root.iter():
            name = node.tag.removeprefix("{http://www.w3.org/1998/Math/MathML}")
            if name not in tags:
                raise ValueError("unsupported MathML")
            node.tag = name
            node.attrib = {k: v for k, v in node.attrib.items() if k in attrs}
        root.set("xmlns", "http://www.w3.org/1998/Math/MathML")
        return Markup(ET.tostring(root, encoding="unicode", short_empty_elements=False))
    except Exception:
        return Markup(
            '<code class="math-error notranslate" translate="no">{}</code>'
        ).format(latex)


def math_ok(latex: str, display: bool = False) -> bool:
    return 'class="math-error' not in str(math_html(latex, display))


def pdf_href(meta: m.DocumentMeta, chapter: m.Chapter, target: m.PdfLinkTarget):
    shared = page_chapters(meta, target.page)
    if len(shared) > 1:
        suffix = f"?y={target.y:.3f}" if target.y is not None else ""
        return f"/read/{meta.doc_id}/@p{target.page}{suffix}"
    if not shared:
        return None
    prefix = "" if shared[0] == chapter else f"/read/{meta.doc_id}/{shared[0].slug}"
    return f"{prefix}#page-{target.page}"


def linked_runs(items, meta=None, chapter=None):
    def href(run):
        if run.pdf_target and meta is not None:
            return pdf_href(meta, chapter, run.pdf_target)
        return safe_href(run.target if isinstance(run, m.RefRun) else run.href)

    for target, runs in groupby(items, href):
        yield target, list(runs)


def slice_revision(sl: m.Slice) -> str:
    return sha256(sl.model_dump_json().encode()).hexdigest()[:16]


def crop_size(block, page):
    x0, y0, x1, y1 = block.bbox or (0, 0, 1, 1)
    return max(1, round((x1 - x0) * page.width_pt)), max(
        1, round((y1 - y0) * page.height_pt)
    )


def engine_context(directory, chapter, ns_by_page=None, ocr_by_page=None):
    if ns_by_page is None:
        state = Store.read_state(directory)
        ns_by_page = {
            n: state.namespace_for(n)
            for n in range(chapter.start_page, chapter.end_page + 1)
        }
    infos = {
        ns: Store.read_engine_info(directory, ns) for ns in set(ns_by_page.values())
    }
    if ocr_by_page is None:
        ocr_by_page = {
            n: bool(infos[ns] and infos[ns].supports_ocr)
            for n, ns in ns_by_page.items()
        }
    return ns_by_page, ocr_by_page, infos


def chapter_inputs(
    directory, chapter, ns_by_page=None, ocr_by_page=None, *, blocked=(), fresh=False
):
    ns_by_page, ocr_by_page, infos = engine_context(
        directory, chapter, ns_by_page, ocr_by_page
    )
    index = load_textlayer(directory)
    slices = {}
    for n in range(chapter.start_page, chapter.end_page + 1):
        namespace = ns_by_page.get(n, "")
        if (namespace, n) in blocked:
            continue
        engine = directory / "engines" / namespace
        if infos.get(namespace) and (sl := load_ready_slice(engine, n)):
            if (
                fresh
                and sl.normalizer_version != VERSION
                and (engine / "raw" / f"p{n:04}.json").is_file()
            ):
                continue
            slices[n] = sl
    return slices, index, ns_by_page, ocr_by_page


def chapter_content(
    directory, meta, chapter, ns_by_page=None, ocr_by_page=None, *, inputs=None
):
    slices, index, ns_by_page, ocr_by_page = (
        inputs
        if inputs is not None
        else chapter_inputs(directory, chapter, ns_by_page, ocr_by_page)
    )
    items = assemble_slots(meta, chapter, slices, index, ns_by_page, ocr_by_page)
    return items, item_renderer(meta, chapter, slices, index, ns_by_page), index


def item_renderer(meta, chapter, slices, index, ns_by_page):
    root = f"/assets/{meta.doc_id}"
    tmpl = env.get_template("blocks.html").module
    revisions = {}

    def marker(n):
        return tmpl.marker(meta.pages[n - 1], root)

    def crop_url(b, kind, name):
        if b.page not in revisions:
            revisions[b.page] = slice_revision(slices[b.page])
        return f"{root}/{ns_by_page[b.page]}/{kind}/{name}?v={revisions[b.page]}"

    def render_paragraph(item):
        blocks = [p for p in item.parts if isinstance(p, m.ParagraphBlock)]
        runs = [list(b.runs) for b in blocks]
        joins = [
            join_runs(runs[i], runs[i + 1], index, (b.page, blocks[i + 1].page))
            for i, b in enumerate(blocks[:-1])
        ]
        chunks = []
        i = 0
        for part in item.parts:
            if isinstance(part, Marker):
                chunks.append(marker(part.page))
            else:
                if i:
                    chunks.append(escape(joins[i - 1]))
                chunks.append(tmpl.runs(runs[i], meta, chapter))
                i += 1
        return tmpl.paragraph(
            blocks[0],
            Markup("").join(chunks),
            any(flagged(slices[b.page].signals) for b in blocks),
        )

    def render(item):
        if isinstance(item, Marker):
            return marker(item.page)
        if isinstance(item, Warning):
            return tmpl.warning(item.page, root)
        if isinstance(item, SegmentSlot):
            return tmpl.segment(item, meta.pages, root, crop_url)
        if isinstance(item, PageCard):
            return tmpl.page_card(item, meta.pages[item.page - 1], root)
        if isinstance(item, Paragraph):
            return render_paragraph(item)
        return tmpl.block(
            item,
            root,
            ns_by_page.get(item.page, ""),
            flagged(slices[item.page].signals),
            meta,
            chapter,
            crop_url,
        )

    return render


def chapter_html(
    directory: Path,
    meta: m.DocumentMeta,
    chapter: m.Chapter,
    ns_by_page=None,
    ocr_by_page=None,
    *,
    inputs=None,
    state=None,
    workbench=False,
    engines=(),
):
    items, render, index = chapter_content(
        directory,
        meta,
        chapter,
        ns_by_page,
        ocr_by_page,
        inputs=inputs,
    )
    state = state or Store.read_state(directory)
    headings = [item for item in items if isinstance(item, m.HeadingBlock)]
    navigation = []
    used = set()
    for entry in all_entries(meta.toc):
        if chapter.start_page <= entry.page <= chapter.end_page:
            match = next(
                (
                    h
                    for h in headings
                    if h.page == entry.page
                    and heading_matches(plain(h.runs), entry.title)
                ),
                None,
            )
            navigation.append(
                (entry.title, match.id if match else f"page-{entry.page}")
            )
            if match:
                used.add(match.id)
    navigation.extend((plain(h.runs), h.id) for h in headings if h.id not in used)
    return env.get_template("chapter.html").render(
        meta=meta,
        chapter=chapter,
        items=map(render, items),
        has_pending=any(isinstance(item, SegmentSlot) for item in items),
        language=language_for_chapter(meta, chapter.slug, index),
        navigation=navigation,
        engines=engines,
        state=state,
        progress_json=state.progress.model_dump(mode="json")
        if state.progress
        else None,
        workbench=workbench,
    )


def table_html(sanitized: str):
    # nh3 has already reduced the markup to table tags and numeric layout attributes.
    pieces = re.split(r"(<[^>]+>)", sanitized)
    render_runs = env.get_template("blocks.html").module.runs
    for i in range(0, len(pieces), 2):
        pieces[i] = render_runs(split_math(unescape(pieces[i])))
    return Markup("".join(pieces))


env.globals.update(
    math_html=math_html,
    math_ok=math_ok,
    table_html=table_html,
    linked_runs=linked_runs,
    crop_size=crop_size,
)
