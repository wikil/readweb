import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import partial
from html import unescape
from math import ceil, floor, pi
from pathlib import Path
from statistics import median

import nh3
import pypdfium2 as pdf

from readweb.adapters.pdf.adapter import PDF_GATE, image, page_region, visible_bbox
from readweb.adapters.pdf.links import LinkIndex
from readweb.adapters.pdf.plugin_base import EngineInfo, PageResult
from readweb.adapters.pdf.textlayer import TextLayerIndex, band_for, pattern
from readweb.core import models as m
from readweb.core.inline import safe_href, split_math
from readweb.core.models import RawLabel as L

from .link_runs import bind_links

VERSION = "10"
RECALL = 0.97
PRECISION = 0.95
MIN_MISSING_WORDS = 8
HARD_RECALL = 0.85
FLOATS = (m.FigureBlock, m.TableBlock, m.FootnoteBlock)
_DOT_LEADER_RE = re.compile(
    r"(?:\\ldots|\\cdots|\\dots|\.)(?:\s*(?:\\ldots|\\cdots|\\dots|\.)){3,40}"
)
_FOOTNOTE_SUP_RE = re.compile(r"^(?:\{\})?\^\{?\d+\}?$")
_EQ_TAG_RE = re.compile(r"(?:\\qquad|\\quad|\s)*\\tag\*?\{([^{}]+)\}\s*$")
# Strict Arabic or valid Roman numeral (avoids matching English words like "mid", "dim", "civil").
_PAGE_NUM_RE = re.compile(
    r"^(?:\d+|(?=.)m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3}))$",
    re.I,
)
_DETACHED_ACCENT_RE = re.compile(r"[\u00b4\u00a8\u02dd\u02c6\u02dc\u02d8\u02d9\u02da]")
_GREEK_TO_CHAR = {
    "alpha": "α",
    "beta": "β",
    "gamma": "γ",
    "delta": "δ",
    "epsilon": "ε",
    "varepsilon": "ε",
    "zeta": "ζ",
    "eta": "η",
    "theta": "θ",
    "vartheta": "θ",
    "iota": "ι",
    "kappa": "κ",
    "lambda": "λ",
    "mu": "μ",
    "nu": "ν",
    "xi": "ξ",
    "pi": "π",
    "rho": "ρ",
    "sigma": "σ",
    "tau": "τ",
    "upsilon": "υ",
    "phi": "φ",
    "varphi": "φ",
    "chi": "χ",
    "psi": "ψ",
    "omega": "ω",
}
_VISIBLE_MATH_OPS = {
    "min",
    "max",
    "log",
    "ln",
    "lg",
    "exp",
    "sin",
    "cos",
    "tan",
    "inf",
    "sup",
    "lim",
    "arg",
    "det",
    "dim",
    "deg",
    "gcd",
    "pr",
    "mod",
}
TABLE_TAGS = {
    "table",
    "thead",
    "tbody",
    "tfoot",
    "th",
    "tr",
    "td",
    "caption",
    "colgroup",
    "col",
}


def word_tokens(
    text: str,
    compounds: set[str] | None = None,
    parsed: Counter[str] | None = None,
) -> list[str]:
    # Strip PDF detached spacing accents (e.g. G´acs, Vit´anyi, na¨ıve) before NFKC inserts spaces.
    text = _DETACHED_ACCENT_RE.sub("", text).replace("\u0131", "i")
    text = unicodedata.normalize("NFKC", text)
    text = "".join(
        c
        for c in unicodedata.normalize("NFKD", text)
        if unicodedata.category(c) != "Mn"
    )
    text = text.casefold().replace("\u00ad", "")

    def resolve_discretionary(match: re.Match[str]) -> str:
        first, second = match.groups()
        if (compounds and f"{first}-{second}" in compounds) or (
            parsed is not None
            and first in parsed
            and second in parsed
            and (first + second) not in parsed
        ):
            return f"{first}-{second}"
        return first + second

    # PDFium discretionary line-break marker: keep hyphen for true compounds, join soft breaks.
    text = re.sub(r"([^\W\d_]+)\x02([^\W\d_]+)", resolve_discretionary, text)
    text = re.sub(r"(?<=\w)\x02(?=\w)", "", text)
    text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "", text)
    return re.findall(r"[\u3400-\u9fff]|[^\W\d_\u3400-\u9fff]+|\d+", text)


def words(text, compounds=None, parsed=None) -> Counter[str]:
    return Counter(word_tokens(text, compounds, parsed))


def plain(runs: list[m.InlineRun], math: bool = True) -> str:
    return "".join(
        r.latex
        if isinstance(r, m.MathRun) and math
        else " "
        if isinstance(r, m.MathRun)
        else r.text
        for r in runs
    )


def fix_line_breaks(text: str, index: TextLayerIndex, trusted: bool) -> str:
    def join(match):
        first, last = match.groups()
        hyphen = (
            "-"
            if not trusted or (first + "-" + last).casefold() in index.compounds
            else ""
        )
        return first + hyphen + last

    return re.sub(r"([^\W\d_]+)-[ \t]*\r?\n[ \t]*([^\W\d_]+)", join, text)


def clean_runs(runs, index, trusted):
    return [
        r.model_copy(
            update={
                "href": safe_href(r.href),
                "pdf_target": None,
                "text": fix_line_breaks(r.text, index, trusted),
            }
        )
        if isinstance(r, m.TextRun)
        else r.model_copy(update={"target": safe_href(r.target), "pdf_target": None})
        if isinstance(r, m.RefRun)
        else r.model_copy(update={"href": safe_href(r.href), "pdf_target": None})
        for r in runs
    ]


def flagged(signals: m.PageSignals | None) -> bool:
    if not signals:
        return False
    low_recall = bool(
        signals.text_recall is not None
        and signals.text_recall < RECALL
        and (
            signals.missing_words is None
            or signals.missing_words >= MIN_MISSING_WORDS
            or signals.text_recall < HARD_RECALL
        )
    )
    return bool(
        signals.suspect_dropped
        or low_recall
        or (signals.max_missing_run or 0) >= 4
        or (signals.text_precision is not None and signals.text_precision < PRECISION)
    )


def heading_key(text: str) -> str:
    return re.sub(r"[^\w]+", "", " ".join(text.casefold().split()))


def heading_matches(heading_text: str, toc_title: str) -> bool:
    a, b = heading_key(heading_text), heading_key(toc_title)
    if not a or not b:
        return False
    if a == b:
        return True
    if len(b) >= 4 and b in a:
        return True
    return SequenceMatcher(None, a, b).ratio() >= 0.8


def is_body_block(block: m.Block) -> bool:
    if isinstance(block, FLOATS):
        return False
    if isinstance(block, m.ParagraphBlock) and block.role == "caption":
        return False
    return True


def _strip_trailing_footnote_runs(runs: list[m.InlineRun]) -> list[m.InlineRun]:
    end = len(runs)
    while end > 0:
        r = runs[end - 1]
        if isinstance(r, m.RefRun) and r.kind == "footnote":
            end -= 1
        elif isinstance(r, m.TextRun) and (r.script == "sup" or not r.text.strip()):
            end -= 1
        elif isinstance(r, m.MathRun) and _FOOTNOTE_SUP_RE.fullmatch(r.latex.strip()):
            end -= 1
        else:
            break
    return runs[:end]


def _math_symbol_tokens(latex: str) -> Counter[str]:
    def replace_cmd(match: re.Match[str]) -> str:
        cmd = match.group(1)
        low = cmd.lower()
        if low in _GREEK_TO_CHAR:
            return f" {_GREEK_TO_CHAR[low]} "
        if low in _VISIBLE_MATH_OPS:
            return f" {low} "
        return " "

    stripped = re.sub(r"\\([A-Za-z]+)", replace_cmd, latex)
    toks = list(words(stripped).elements())
    result = Counter(toks)
    # Account for PDF text layers that glue adjacent math tokens (e.g. d_model -> dmodel, C_\min -> cmin, \alpha_N -> αn).
    for i in range(len(toks) - 1):
        joined = toks[i] + toks[i + 1]
        if joined.isalpha() or joined.isdigit():
            result[joined] += 1
    for i in range(len(toks) - 2):
        joined3 = toks[i] + toks[i + 1] + toks[i + 2]
        if joined3.isalpha() or joined3.isdigit():
            result[joined3] += 1
    if 2 <= len(toks) <= 4:
        whole = "".join(toks)
        if whole.isalpha() or whole.isdigit():
            result[whole] += 1
    return result


def _is_repetition_loop(text: str) -> bool:
    # A severe VLM collapse spamming dots/ellipses all the way to the end of the block with no recovery.
    if re.search(
        r"(?:\\ldots|\\cdots|\\dots|\.)(?:\s*(?:\\ldots|\\cdots|\\dots|\.)){60,}\s*$",
        text,
    ):
        return True
    # Bounded TOC / List-of-Figures dot leaders are normal formatting, not loops.
    cleaned = _DOT_LEADER_RE.sub(" ", text)
    for match in re.finditer(r"(.{14,120}?)\1{3}", cleaned):
        if len(re.findall(r"[A-Za-z\u3400-\u9fff]", match.group(1))) >= 2:
            return True
    return bool(re.search(r"\b([A-Za-z\u3400-\u9fff]{2,})(?:\s+\1){7}\b", cleaned))


def _extract_equation_tag(latex: str) -> tuple[str, str | None]:
    match = _EQ_TAG_RE.search(latex)
    if not match:
        return latex, None
    tag = match.group(1).strip()
    if not (tag.startswith("(") and tag.endswith(")")):
        tag = f"({tag})"
    return latex[: match.start()].rstrip(), tag


def all_entries(entries):
    for entry in entries:
        yield entry
        yield from all_entries(entry.children)


def signals(
    blocks, recall, precision, suspect, missing_words=None, max_missing_run=None
):
    body = [b for b in blocks if is_body_block(b)]
    first = (
        plain(body[0].runs).lstrip()
        if body and isinstance(body[0], m.ParagraphBlock)
        else ""
    )
    last = (
        plain(_strip_trailing_footnote_runs(body[-1].runs)).rstrip()
        if body and isinstance(body[-1], m.ParagraphBlock)
        else ""
    )
    return m.PageSignals(
        ends_open=bool(last and not re.search(r'[.!?。！？]["”’\')\]]*$', last)),
        starts_continuation=bool(
            first and (first[0].islower() or first[0] in ",;，、(")
        ),
        text_recall=recall,
        text_precision=precision,
        suspect_dropped=suspect,
        missing_words=missing_words,
        max_missing_run=max_missing_run,
    )


@dataclass
class PositionedWords:
    box: m.BBox
    tokens: list[str]

    @property
    def y(self):
        return (self.box[1] + self.box[3]) / 2

    @property
    def height(self):
        return self.box[3] - self.box[1]


def contains_center(box, region):
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return region[0] <= x <= region[2] and region[1] <= y <= region[3]


def enclosing(boxes):
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def positioned_words(page, layer, exempt_boxes):
    fragments = []
    glyphs, boxes = [], []
    rotation = page.get_rotation() * pi / 180

    def flush():
        if boxes and (tokens := word_tokens("".join(glyphs))):
            fragments.append(PositionedWords(enclosing(boxes), tokens))
        glyphs.clear()
        boxes.clear()

    for i in range(layer.count_chars()):
        codepoint = pdf.raw.FPDFText_GetUnicode(layer, i)
        if not 0 < codepoint <= 0x10FFFF:
            flush()
            continue
        glyph = chr(codepoint)
        if glyph.isspace() or glyph == "\x02":
            flush()
            continue
        try:
            box = visible_bbox(page, layer.get_charbox(i))
        except pdf.PdfiumError:
            flush()
            continue
        if box[0] >= box[2] or box[1] >= box[3]:
            if boxes and (unicodedata.category(glyph) == "Mn" or glyph == "\u00ad"):
                glyphs.append(glyph)
            continue
        if any(contains_center(box, region) for region in exempt_boxes):
            flush()
            continue
        if box[2] < 0.1 or box[0] > 0.9:
            angle = pdf.raw.FPDFText_GetCharAngle(layer, i)
            if abs((angle - rotation + pi / 2) % pi - pi / 2) > pi / 4:
                flush()
                continue
        if boxes:
            prev = boxes[-1]
            height = max(prev[3] - prev[1], box[3] - box[1])
            if (
                abs(prev[1] + prev[3] - box[1] - box[3]) > height
                or box[0] - prev[2] > 0.014
            ):
                flush()
        glyphs.append(glyph)
        boxes.append(box)
    flush()
    return fragments


def physical_lines(fragments, aspect, gap_factor=1.5):
    height = median(f.height for f in fragments)
    rows = []
    for fragment in sorted(fragments, key=lambda f: f.y):
        if not rows or fragment.y - rows[-1][0].y > 0.55 * height:
            rows.append([])
        rows[-1].append(fragment)
    lines = []
    for row in rows:
        cluster = []
        right = 0.0
        for fragment in sorted(row, key=lambda f: f.box[0]):
            gap = min(0.015, gap_factor * height * aspect)
            if cluster and fragment.box[0] - right > gap:
                lines.append(
                    PositionedWords(
                        enclosing([f.box for f in cluster]),
                        [t for f in cluster for t in f.tokens],
                    )
                )
                cluster = []
            right = max(right, fragment.box[2])
            cluster.append(fragment)
        if cluster:
            lines.append(
                PositionedWords(
                    enclosing([f.box for f in cluster]),
                    [t for f in cluster for t in f.tokens],
                )
            )
    # Tight ink boxes omit the font's ascender and descender space.
    line_height = 1.25 * median(line.height for line in lines)
    return sorted(lines, key=lambda line: line.y), line_height


def same_column_streams(lines, height, aspect):
    successor, incoming = {}, set()
    for i, line in enumerate(lines):
        a = line.box
        candidates = []
        for j in range(i + 1, len(lines)):
            other = lines[j]
            delta = other.y - line.y
            if delta > 2 * height:
                break
            if delta < 0.5 * height or j in incoming:
                continue
            b = other.box
            overlap = min(a[2], b[2]) - max(a[0], b[0])
            aligned = abs(a[0] - b[0]) <= max(0.012, height * aspect)
            if aligned or overlap >= 0.50 * min(a[2] - a[0], b[2] - b[0]):
                if overlap > 0:
                    candidates.append((not aligned, delta, abs(a[0] - b[0]), j))
        if candidates:
            j = min(candidates)[-1]
            successor[i] = j
            incoming.add(j)
    for i in range(len(lines)):
        if i in incoming:
            continue
        stream = list(lines[i].tokens)
        while i in successor:
            i = successor[i]
            stream.extend(lines[i].tokens)
        yield stream


def longest_missing(stream, remaining):
    seen = Counter()
    longest = start = alpha = 0
    for end, token in enumerate(stream):
        seen[token] += 1
        alpha += token.isalpha() and len(token) >= 3
        while seen[token] > remaining[token]:
            dropped = stream[start]
            seen[dropped] -= 1
            alpha -= dropped.isalpha() and len(dropped) >= 3
            start += 1
        if alpha >= 2:
            longest = max(longest, end - start + 1)
    return longest


def missing_run(fragments, remaining, aspect, table_boxes=()):
    if remaining.total() < 4 or not fragments:
        return 0
    tables = [[] for _ in table_boxes]
    prose = []
    for fragment in fragments:
        cells = next(
            (
                cells
                for box, cells in zip(table_boxes, tables, strict=True)
                if contains_center(fragment.box, box)
            ),
            None,
        )
        (prose if cells is None else cells).append(fragment)
    longest = 0
    if prose:
        lines, height = physical_lines(prose, aspect)
        longest = max(
            longest_missing(s, remaining)
            for s in same_column_streams(lines, height, aspect)
        )
    # A semantic table is checked within a cell-like span. Adjacent data columns
    # and successive rows are not consecutive prose.
    for cells in tables:
        if cells:
            lines, _ = physical_lines(cells, aspect, gap_factor=0.36)
            longest = max(
                longest, *(longest_missing(line.tokens, remaining) for line in lines)
            )
    return longest


def suppress_clipped_fragments(fragments, remaining, raw_boxes, source, page_num):
    """PDFium may report glyphs that a form's clipping path hides on the page."""
    unboxed = [
        i
        for i, fragment in enumerate(fragments)
        if any(remaining[t] for t in fragment.tokens)
        and not any(contains_center(fragment.box, b) for b in raw_boxes)
    ]
    if not unboxed:
        return fragments
    hidden = set()
    with image(source, page_num, scale=1, interactive=False).convert("L") as pixels:
        for i in unboxed:
            x0, y0, x1, y1 = fragments[i].box
            with pixels.crop(
                (
                    floor(x0 * pixels.width),
                    floor(y0 * pixels.height),
                    ceil(x1 * pixels.width),
                    ceil(y1 * pixels.height),
                )
            ) as box:
                low, high = box.getextrema()
                if high - low < 16:
                    hidden.add(i)
    return [f for i, f in enumerate(fragments) if i not in hidden]


def _side_by_side(a, b):
    left, top, right, bottom = a.bbox
    x0, y0, x1, y1 = b.bbox
    overlap = min(bottom, y1) - max(top, y0)
    return (right <= x0 or x1 <= left) and overlap >= 0.4 * (
        max(bottom, y1) - min(top, y0)
    )


def _append_caption(target, caption):
    if target.caption:
        target.caption.append(m.TextRun(text=" "))
    target.caption.extend(caption.runs)


# Normalized page units. Allow the gap between a panel and a separate title
# or legend, but don't pull distant captions across unrelated whitespace.
_MAX_CAPTION_GAP = 0.08


def _vertical_gap(caption, top, bottom):
    return max(0.0, top - caption.bbox[3], caption.bbox[1] - bottom)


def _assign_row(groups, row, end, targets, fallback):
    first, last = row[0][0], row[-1][0]
    start = first
    while start and groups[start - 1][0] == L.CAPTION:
        start -= 1
    above = groups[start - 1][1] if start else None
    below = groups[end][1] if end < len(groups) else None
    figures = [f for _, f in row]
    width = max(f.bbox[2] for f in figures) - min(f.bbox[0] for f in figures)
    top = min(f.bbox[1] for f in figures)
    bottom = max(f.bbox[3] for f in figures)
    for i in range(start, end):
        kind, caption = groups[i]
        if kind != L.CAPTION or not isinstance(caption, m.ParagraphBlock):
            continue
        gap = _vertical_gap(caption, top, bottom)
        # Captions between rows are visited twice. Let the nearer row decide
        # the panel, retaining a neighboring standalone figure/table as fallback.
        neighbor = above if i < first else below if i > last else None
        if isinstance(neighbor, (m.FigureBlock, m.TableBlock)):
            distance = _vertical_gap(caption, neighbor.bbox[1], neighbor.bbox[3])
            if distance < gap or (distance == gap and i < first):
                fallback[caption.id] = (
                    neighbor if distance <= _MAX_CAPTION_GAP else None
                )
                continue
        if gap > _MAX_CAPTION_GAP:
            fallback[caption.id] = None
            continue
        x0, y0, x1, _ = caption.bbox
        center = (x0 + x1) / 2
        spans = [f for f in figures if x0 < f.bbox[2] and x1 > f.bbox[0]]
        if len(spans) > 1 and y0 >= min(f.bbox[3] for f in figures):
            targets.setdefault(caption.id, (figures[-1], True))
        elif x1 - x0 < 0.8 * width:
            for f in spans:
                if f.bbox[0] <= center <= f.bbox[2]:
                    if _vertical_gap(caption, f.bbox[1], f.bbox[3]) <= _MAX_CAPTION_GAP:
                        targets.setdefault(caption.id, (f, False))
                    else:
                        fallback[caption.id] = None
                    break


def _panel_targets(groups):
    """Only override adjacency when the neighboring figures form a row."""
    targets = {}
    fallback = {}
    row = []
    for i, (label, block) in enumerate(groups):
        if label == L.CAPTION and isinstance(block, m.ParagraphBlock):
            continue
        figure = isinstance(block, m.FigureBlock)
        if not figure or not all(_side_by_side(f, block) for _, f in row):
            if len(row) > 1:
                _assign_row(groups, row, i, targets, fallback)
            row = []
        if figure:
            row.append((i, block))
    if len(row) > 1:
        _assign_row(groups, row, len(groups), targets, fallback)
    for key, neighbor in fallback.items():
        targets.setdefault(key, (neighbor, False))
    return targets


def normalize(
    raw: PageResult,
    info: EngineInfo,
    meta: m.DocumentMeta,
    index: TextLayerIndex,
    source: Path,
    crop: Callable[[str, m.BBox], str],
    links: LinkIndex | None = None,
) -> m.Slice:
    page_num = raw.page_num
    out = m.Slice(
        normalizer_version=VERSION,
        index=page_num,
        engine=info.name,
        engine_version=raw.provenance.get("engine_version", info.version),
        config_hash=info.config_hash,
        status=raw.status,
        error_kind=raw.error_kind,
    )
    if raw.status == "failed":
        return out
    trusted = index.states[page_num - 1] == "ok"
    ignored = []
    parsed = Counter()
    suspect = False
    entries = list(all_entries(meta.toc))
    inline_regions = []
    groups = []
    run_lists = [clean_runs(b.runs, index, trusted) for b in raw.blocks]
    if links:
        bind_links(raw, run_lists, links.pages.get(page_num, []))
    for i, (b, runs) in enumerate(zip(raw.blocks, run_lists, strict=True)):
        txt = plain(runs)
        band = band_for(b.bbox)
        has_letters = bool(re.search(r"[^\W\d_]", txt))
        repeated = bool(
            trusted and band and has_letters and pattern(txt, band) in index.repeated
        )
        word_total = words(txt).total()
        if b.label in {L.PAGE_HEADER, L.PAGE_FOOTER} or (
            repeated and b.label == L.TEXT and word_total <= 15
        ):
            out.dropped.append(m.DroppedRegion(label=b.label, text=txt, bbox=b.bbox))
            narrow_tb = b.bbox[3] <= 0.085 or b.bbox[1] >= 0.915
            narrow_lr = b.bbox[2] <= 0.085 or b.bbox[0] >= 0.915
            thin_strip = (narrow_tb and (b.bbox[3] - b.bbox[1]) <= 0.045) or (
                narrow_lr and (b.bbox[2] - b.bbox[0]) <= 0.085
            )
            page_num_only = bool(
                b.label in {L.PAGE_HEADER, L.PAGE_FOOTER}
                and _PAGE_NUM_RE.fullmatch(txt.strip())
                and (b.bbox[3] <= 0.12 or b.bbox[1] >= 0.88)
            )
            if repeated or page_num_only or (thin_strip and word_total <= 16):
                ignored.append(b.bbox)
            else:
                suspect = True
            continue
        block_id = f"p{page_num:04}-b{i + 1:02}"
        attrs = dict(id=block_id, page=page_num, bbox=b.bbox, confidence=b.confidence)

        clip = partial(crop, block_id, b.bbox)

        label = b.label
        table = nh3.clean(
            b.table_html or "",
            tags=TABLE_TAGS,
            attributes={"td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}},
        )
        recognized = txt or b.latex or b.code_text or ""
        loop = _is_repetition_loop(recognized)
        reason = (
            "low confidence"
            if b.confidence is not None and b.confidence < 0.5
            else "repeated output"
            if loop
            else None
        )
        block = None
        if reason is None:
            if label in {L.TEXT, L.CAPTION} and txt.strip():
                block = m.ParagraphBlock(
                    type="paragraph",
                    role="caption" if label == L.CAPTION else None,
                    runs=runs,
                    **attrs,
                )
            elif label in {L.SECTION_HEADER, L.TITLE} and txt.strip():
                matches = [
                    (
                        SequenceMatcher(
                            None, heading_key(txt), heading_key(e.title)
                        ).ratio(),
                        e.level,
                    )
                    for e in entries
                    if e.page == page_num
                ]
                score, level = max(matches, default=(0, 0))
                numbering = re.match(r"^\s*([A-Z]?\d+(?:\.\d+)*)\.?\s", txt)
                inferred = (
                    numbering[1].count(".") + 1
                    if numbering
                    else (2 if label == L.SECTION_HEADER else 1)
                )
                block = m.HeadingBlock(
                    type="heading",
                    level=max(
                        1,
                        min(
                            6,
                            level if score >= 0.8 else b.level_hint or inferred,
                        ),
                    ),
                    runs=runs,
                    **attrs,
                )
            elif label == L.PICTURE:
                block = m.FigureBlock(type="figure", crop=clip(), **attrs)
            elif label == L.TABLE:
                block = m.TableBlock(
                    type="table",
                    table_html=table if re.search(r"<t[dh][ >]", table) else None,
                    crop=None if re.search(r"<t[dh][ >]", table) else clip(),
                    **attrs,
                )
            elif label == L.FORMULA and b.latex:
                eq_latex, eq_tag = _extract_equation_tag(b.latex)
                block = m.EquationBlock(
                    type="equation", latex=eq_latex or b.latex, tag=eq_tag, **attrs
                )
            elif label == L.CODE and b.code_text:
                block = m.CodeBlock(type="code", code_text=b.code_text, **attrs)
            elif label == L.FOOTNOTE and txt.strip():
                block = m.FootnoteBlock(type="footnote", runs=runs, **attrs)
            elif label in {L.LIST_ITEM, L.REFERENCE, L.DOCUMENT_INDEX} and txt.strip():
                role = {L.REFERENCE: "references", L.DOCUMENT_INDEX: "toc"}.get(label)
                item = m.ListItem(runs=runs, bbox=b.bbox)
                if (
                    groups
                    and groups[-1][0] == label
                    and isinstance(groups[-1][1], m.ListBlock)
                ):
                    parent = groups[-1][1]
                    items = parent.items
                    for _ in range(min(16, b.list_level or 0)):
                        if not items:
                            break
                        items = items[-1].children
                    items.append(item)
                    parsed.update(words(plain(runs, False)))
                    continue
                block = m.ListBlock(
                    type="list",
                    role=role,
                    ordered=bool(re.match(r"^\d+[.)]", txt)),
                    items=[item],
                    **attrs,
                )
        if block is None:
            block = m.FallbackBlock(
                type="fallback",
                crop=clip(),
                reason=reason or "unrecognized or empty block",
                crop_kind="graphic"
                if label in {L.PICTURE, L.TABLE} or not recognized
                else "text",
                **attrs,
            )
        if isinstance(block, (m.EquationBlock, m.FigureBlock, m.FallbackBlock)) or (
            isinstance(block, m.TableBlock) and block.table_html is None and block.crop
        ):
            ignored.append(b.bbox)
        elif not isinstance(block, m.FallbackBlock):
            content = runs
            if isinstance(block, m.CodeBlock):
                content = [m.TextRun(text=block.code_text)]
            elif isinstance(block, m.TableBlock):
                content = split_math(unescape(re.sub(r"<[^>]+>", " ", table)))
            prose = words(plain(content, False))
            parsed.update(prose)
            # Exempt only matching formula glyphs left in the same region after accounting for prose.
            # This preserves evidence for missing prose and repeated output elsewhere on the page.
            symbols = Counter()
            for run in content:
                if isinstance(run, m.MathRun):
                    symbols.update(_math_symbol_tokens(run.latex))
            if symbols:
                inline_regions.append((b.bbox, prose, symbols))
        groups.append((label, block))
    panel_targets = _panel_targets(groups)
    shared_captions = []
    # Captions can consist of consecutive panel labels and the main caption.
    i = 0
    while i < len(groups):
        label, block = groups[i]
        if label != L.CAPTION or not isinstance(block, m.ParagraphBlock):
            out.blocks.append(block)
            i += 1
            continue
        end = i + 1
        while (
            end < len(groups)
            and groups[end][0] == L.CAPTION
            and isinstance(groups[end][1], m.ParagraphBlock)
        ):
            end += 1
        neighbors = [groups[j][1] for j in (i - 1, end) if 0 <= j < len(groups)]
        adjacent = next(
            (n for n in neighbors if isinstance(n, (m.FigureBlock, m.TableBlock))), None
        )
        for _, caption in groups[i:end]:
            target, shared = panel_targets.get(caption.id, (adjacent, False))
            if target is None:
                out.blocks.append(caption)
            elif shared:
                shared_captions.append((target, caption))
            else:
                _append_caption(target, caption)
        i = end
    for target, caption in shared_captions:
        _append_caption(target, caption)
    recall = precision = None
    missing_words = max_missing_run = None
    if trusted:
        with (
            PDF_GATE.acquire(interactive=False),
            closing(pdf.PdfDocument(source)) as doc,
            closing(doc[page_num - 1]) as page,
            closing(page.get_textpage()) as layer,
        ):
            ref = words(layer.get_text_bounded(), index.compounds, parsed)
            for box in ignored:
                ref -= words(
                    layer.get_text_bounded(*page_region(page, box)),
                    index.compounds,
                    parsed,
                )
            for box, prose, symbols in inline_regions:
                region = words(
                    layer.get_text_bounded(*page_region(page, box)),
                    index.compounds,
                    parsed,
                )
                ref -= (region - prose) & symbols & (ref - parsed)
            remaining = ref - parsed
            fragments = (
                positioned_words(page, layer, ignored) if remaining.total() >= 4 else []
            )
        page_info = meta.pages[page_num - 1]
        aspect = page_info.height_pt / page_info.width_pt
        tables = [
            b.bbox
            for b in out.blocks
            if isinstance(b, m.TableBlock) and b.table_html and b.bbox
        ]
        max_missing_run = missing_run(fragments, remaining, aspect, tables)
        if max_missing_run >= 4:
            visible = suppress_clipped_fragments(
                fragments, remaining, [b.bbox for b in raw.blocks], source, page_num
            )
            if len(visible) != len(fragments):
                max_missing_run = missing_run(visible, remaining, aspect, tables)
        hits = (ref & parsed).total()
        missing_words = ref.total() - hits
        recall = hits / ref.total() if ref else 1.0
        precision = hits / parsed.total() if parsed else float(not ref)
    out.signals = signals(
        out.blocks, recall, precision, suspect, missing_words, max_missing_run
    )
    return out
