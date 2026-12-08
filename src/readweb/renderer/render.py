import re
from functools import lru_cache
from html import unescape
from pathlib import Path
from xml.etree import ElementTree as ET

from jinja2 import Environment, PackageLoader, select_autoescape
from latex2mathml.converter import convert
from markupsafe import Markup, escape

from readweb.adapters.pdf.plugin_base import EngineInfo
from readweb.adapters.pdf.textlayer import TextLayerIndex
from readweb.core import models as m
from readweb.core.inline import split_math
from readweb.pipeline.normalize import (
    all_entries,
    flagged,
    heading_matches,
    plain,
)
from readweb.pipeline.parse import resolve_slice

from .flow import Marker, Paragraph, Placeholder, Warning, assemble, join_runs
from .language import chapter_language

env = Environment(
    loader=PackageLoader("readweb.renderer", "templates"),
    autoescape=select_autoescape(),
)


_ENV_REWRITES = (
    (
        re.compile(r"\\begin\{(?:aligned|align\*?)\}(.*?)\\end\{(?:aligned|align\*?)\}", re.DOTALL),
        r"\\begin{array}{rl}\1\\end{array}",
    ),
    (
        re.compile(r"\\begin\{(?:gathered|gather\*?)\}(.*?)\\end\{(?:gathered|gather\*?)\}", re.DOTALL),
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


def chapter_html(directory: Path, meta: m.DocumentMeta, chapter: m.Chapter):
    state_path = directory / "state.json"
    namespace = ""
    info = None
    engine_dir = directory
    if state_path.exists():
        namespace = m.DocumentState.model_validate_json(
            state_path.read_bytes()
        ).active_engine
        engine_dir = directory / "engines" / namespace
        info_path = engine_dir / "info.json"
        if info_path.is_file():
            info = EngineInfo.model_validate_json(info_path.read_bytes())
    path = directory / "textlayer.json"
    index = (
        TextLayerIndex.model_validate_json(path.read_bytes()) if path.exists() else None
    )
    slices = {}
    for n in range(chapter.start_page, chapter.end_page + 1):
        if info is None:
            break
        sl = resolve_slice(directory, meta, engine_dir, info, index, n)
        if sl is not None:
            slices[n] = sl
    items = assemble(meta, chapter, slices, index, info.supports_ocr if info else False)
    root = f"/assets/{meta.doc_id}"
    tmpl = env.get_template("blocks.html").module

    def marker(n):
        return tmpl.marker(meta.pages[n - 1], root)

    def render(item):
        if isinstance(item, Marker):
            return marker(item.page)
        if isinstance(item, Warning):
            return tmpl.warning(item.page, root)
        if isinstance(item, Placeholder):
            return tmpl.placeholder(item, meta.pages[item.page - 1], root, namespace)
        if isinstance(item, Paragraph):
            blocks = [p for p in item.parts if isinstance(p, m.ParagraphBlock)]
            runs = [list(b.runs) for b in blocks]
            joins = [
                join_runs(runs[i], runs[i + 1], index, (b.page, blocks[i + 1].page))
                for i, b in enumerate(blocks[:-1])
            ]
            chunks = [tmpl.runs(runs[0])]
            for i, b in enumerate(blocks[1:]):
                chunks.extend(
                    (marker(b.page), escape(joins[i]), tmpl.runs(runs[i + 1]))
                )
            return tmpl.paragraph(
                blocks[0],
                Markup("").join(chunks),
                any(flagged(slices[b.page].signals) for b in blocks),
            )
        return tmpl.block(item, root, namespace, flagged(slices[item.page].signals))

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
        language=chapter_language(slices),
        navigation=navigation,
    )


def table_html(sanitized: str):
    # nh3 has already reduced the markup to table tags and numeric layout attributes.
    pieces = re.split(r"(<[^>]+>)", sanitized)
    render_runs = env.get_template("blocks.html").module.runs
    for i in range(0, len(pieces), 2):
        pieces[i] = render_runs(split_math(unescape(pieces[i])))
    return Markup("".join(pieces))


env.globals.update(math_html=math_html, math_ok=math_ok, table_html=table_html)
