import re
from collections import defaultdict, deque
from dataclasses import dataclass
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
    flagged,
    heading_key,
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
    chapter_blocks,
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
    directory,
    meta,
    chapter,
    ns_by_page=None,
    ocr_by_page=None,
    *,
    inputs=None,
    bookmarks=None,
):
    slices, index, ns_by_page, ocr_by_page = (
        inputs
        if inputs is not None
        else chapter_inputs(directory, chapter, ns_by_page, ocr_by_page)
    )
    items = assemble_slots(meta, chapter, slices, index, ns_by_page, ocr_by_page)
    return (
        items,
        item_renderer(meta, chapter, slices, index, ns_by_page, bookmarks=bookmarks),
        index,
    )


@dataclass(frozen=True)
class Bookmark:
    index: int
    title: str
    page: int
    level: int
    slug: str


def book_toc(meta: m.DocumentMeta) -> list[Bookmark]:
    """Use frozen root/child chapter starts, never the shared-page redirect."""
    if not meta.toc:
        return [
            Bookmark(i, c.title, c.start_page, 1, c.slug)
            for i, c in enumerate(meta.chapters)
        ]

    # toc-l1@1 promotes *all* eligible children of roots over one common
    # span limit. Recover the interval sizes from the frozen promotion count,
    # without assuming today's limit or treating identical titles as boundaries.
    units = [c for c in meta.chapters if c.kind == "chapter"]
    roots = sorted(enumerate(meta.toc), key=lambda pair: pair[1].page)
    spans = []
    for i, (_, root) in enumerate(roots):
        end = roots[i + 1][1].page if i + 1 < len(roots) else meta.page_count
        count = sum(root.page <= child.page <= end for child in root.children)
        spans.append((end - root.page + 1, i, count))
    sizes = [1] * len(roots)
    remaining = len(units) - len(roots)
    for _, i, count in sorted(spans, reverse=True):
        if remaining <= 0:
            break
        sizes[i] += count
        remaining -= count

    intervals = {}
    start = 0
    for (index, _), size in zip(roots, sizes, strict=True):
        intervals[index] = units[start : start + size]
        start += size

    result = []

    def visit(entry, owner, promoted=None):
        if not owner or not owner.start_page <= entry.page <= owner.end_page:
            # Short documents, or an out-of-order destination outside its parent.
            owner = page_chapters(meta, entry.page)[-1]
        result.append(
            Bookmark(len(result), entry.title, entry.page, entry.level, owner.slug)
        )
        for child in entry.children:
            candidates = promoted and promoted.get((child.page, child.title))
            visit(child, candidates.popleft() if candidates else owner)

    for index, root in enumerate(meta.toc):
        group = intervals[index]
        promoted = defaultdict(deque)
        for c in group[1:]:
            promoted[c.start_page, c.start_heading or c.title].append(c)
        visit(root, group[0] if group else None, promoted)

    front = meta.chapters[0]
    if front.kind == "frontmatter" and not any(b.slug == front.slug for b in result):
        # Synthetic entry: keep the original zero-based data-toc indices intact.
        level = min(b.level for b in result)
        result.insert(0, Bookmark(-1, front.title, front.start_page, level, front.slug))
    return result


def heading_bookmarks(blocks, entries):
    """Match a complete chapter page, independent of SSE batch or slot order."""
    headings = {
        block.id: plain(block.runs)
        for block in blocks
        if isinstance(block, m.HeadingBlock)
    }
    matched = {}
    remaining = list(entries)

    def exact(title, label):
        return bool(heading_key(label)) and heading_key(title) == heading_key(label)

    # Reserve exact titles first so a fuzzy prefix cannot steal a sibling.
    for matches in (exact, heading_matches):
        for entry in remaining[:]:
            for key, title in headings.items():
                if key not in matched and matches(title, entry.title):
                    matched[key] = entry.index
                    remaining.remove(entry)
                    break
    return matched


def item_renderer(meta, chapter, slices, index, ns_by_page, *, bookmarks=None):
    if bookmarks is None:
        bookmarks = book_toc(meta) if meta.toc else []
    by_page = defaultdict(list)
    for entry in bookmarks:
        if entry.slug == chapter.slug:
            by_page[entry.page].append(entry)

    # Most event batches touch very few pages. Only match pages being emitted.
    @lru_cache(maxsize=None)
    def matched(page):
        blocks = chapter_blocks(meta, chapter, page, slices[page].blocks)
        return heading_bookmarks(blocks, by_page[page])

    root = f"/assets/{meta.doc_id}"
    tmpl = env.get_template("blocks.html").module
    revisions = {}

    def marker(n, next_bbox=None):
        return tmpl.marker(meta.pages[n - 1], root, next_bbox)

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
                # A figure-only page can add a marker without a paragraph block.
                next_bbox = (
                    blocks[i].bbox
                    if i < len(blocks) and blocks[i].page == part.page
                    else None
                )
                chunks.append(marker(part.page, next_bbox))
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
            matched(item.page).get(item.id)
            if isinstance(item, m.HeadingBlock) and item.page in by_page
            else None,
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
    prev_chapter=None,
    next_chapter=None,
    engine_settings=None,
    engine_status=None,
    doc_engine="",
    doc_engine_label="",
    doc_engine_price_per_1k=None,
    doc_engine_price_label="",
    engine_providers=(),
    chapter_stats=None,
    auth_enabled=False,
):
    book = book_toc(meta)
    items, render, index = chapter_content(
        directory,
        meta,
        chapter,
        ns_by_page,
        ocr_by_page,
        inputs=inputs,
        bookmarks=book if meta.toc else [],
    )
    state = state or Store.read_state(directory)
    outline = [b for b in book if meta.toc and b.slug == chapter.slug]
    # A stable page sort keeps DOM order within a page, including unmatched titles.
    headings = sorted(
        (item for item in items if isinstance(item, m.HeadingBlock)),
        key=lambda h: h.page,
    )
    use_bookmarks = len(outline) >= 2
    if use_bookmarks:
        navigation = [(b.title, f"page-{b.page}", b.level, b.index) for b in outline]
    else:
        navigation = [
            (title, h.id, h.level, None)
            for h in headings
            if (title := plain(h.runs).strip())
        ]
    return env.get_template("chapter.html").render(
        meta=meta,
        chapter=chapter,
        items=map(render, items),
        has_pending=any(isinstance(item, SegmentSlot) for item in items),
        language=language_for_chapter(meta, chapter.slug, index),
        navigation=navigation,
        use_bookmarks=use_bookmarks,
        min_level=min((row[2] for row in navigation), default=1),
        book=book,
        min_book_level=min((b.level for b in book), default=1),
        engines=engines,
        state=state,
        progress_json=state.progress.model_dump(mode="json")
        if state.progress
        else None,
        workbench=workbench,
        prev_chapter=prev_chapter,
        next_chapter=next_chapter,
        engine_settings=engine_settings,
        engine_status=engine_status,
        doc_engine=doc_engine,
        doc_engine_label=doc_engine_label,
        doc_engine_price_per_1k=doc_engine_price_per_1k,
        doc_engine_price_label=doc_engine_price_label,
        engine_providers=list(engine_providers),
        chapter_stats=chapter_stats,
        auth_enabled=auth_enabled,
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
