"""Resolve chapter boundaries into finalized items and replaceable DOM intervals."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from readweb.adapters.pdf.textlayer import TextLayerIndex
from readweb.core import models as m
from readweb.pipeline.normalize import flagged, heading_matches, is_body_block, plain


@dataclass(frozen=True)
class Marker:
    page: int


@dataclass(frozen=True)
class Paragraph:
    parts: list[m.ParagraphBlock | Marker]


@dataclass(frozen=True)
class Warning:
    page: int


@dataclass(frozen=True)
class PageCard:
    page: int
    reason: str


type FinalizedItem = Marker | Paragraph | Warning | PageCard | m.Block


@dataclass(frozen=True)
class SlotPart:
    id: str
    page: int
    anchor: bool
    boxes: tuple[m.Block, ...] = ()


@dataclass(frozen=True)
class SegmentSlot:
    id: str
    parts: tuple[SlotPart, ...]

    @property
    def pages(self) -> list[int]:
        return [p.page for p in self.parts]


@dataclass
class _Piece:
    page: int
    kind: str
    items: list[FinalizedItem] = field(default_factory=list)
    pending: bool = False

    def slot_part(self):
        boxes = []
        for item in self.items:
            if isinstance(item, Paragraph):
                boxes.extend(b for b in item.parts if isinstance(b, m.ParagraphBlock))
            elif isinstance(item, m.BlockBase):
                boxes.append(item)
        anchor = self.kind == "full" or any(isinstance(i, Marker) for i in self.items)
        return SlotPart(f"p{self.page:04}:{self.kind}", self.page, anchor, tuple(boxes))


@dataclass
class _Boundary:
    head: int | None = None
    tail: int | None = None
    bridge: int | None = None
    pending: bool = False


def page_chapters(meta: m.DocumentMeta, page: int):
    return [c for c in meta.chapters if c.start_page <= page <= c.end_page]


def chapter_cuts(shared, blocks):
    cuts = [0]
    for c in shared[1:]:
        title = c.start_heading or ""
        match = next(
            (
                i
                for i, b in enumerate(blocks)
                if i >= cuts[-1]
                and isinstance(b, m.HeadingBlock)
                and heading_matches(plain(b.runs), title)
            ),
            None,
        )
        if match is None:
            cuts = [0] * len(cuts)
            match = 0
        cuts.append(match)
    cuts.append(len(blocks))
    return cuts


def chapter_blocks(meta, chapter, page, blocks):
    shared = page_chapters(meta, page)
    cuts = chapter_cuts(shared, blocks)
    idx = shared.index(chapter)
    return blocks[cuts[idx] : cuts[idx + 1]]


def resolve_page_chapter(meta, page, y, sl=None, bookmark_y=None):
    shared = page_chapters(meta, page)
    if len(shared) <= 1:
        return next(iter(shared), None)
    if sl is not None and sl.status == "ok" and sl.blocks:
        cuts = chapter_cuts(shared, sl.blocks)
        visible = [
            (c, sl.blocks[a])
            for c, a, b in zip(shared, cuts, cuts[1:], strict=False)
            if a < b
        ]
        if not visible:
            return shared[-1]
        if y is None:
            return visible[-1][0]
        selected = visible[0][0]
        for c, first in visible[1:]:
            start = first.bbox[1] if first.bbox else (bookmark_y or {}).get(c.slug)
            if start is None or y >= start:
                selected = c
        return selected
    if y is not None and bookmark_y:
        starts = [(c, bookmark_y[c.slug]) for c in shared[1:] if c.slug in bookmark_y]
        if starts:
            return next((c for c, start in reversed(starts) if y >= start), shared[0])
    return shared[-1]


def _page_pieces(meta, chapter, n, sl, index, has_ocr, pieces):
    def add(kind, items, pending=False):
        pieces.append(_Piece(n, kind, items, pending))
        return len(pieces) - 1

    state = index.states[n - 1] if index else None
    scan = state == "none" and not has_ocr
    transient = sl is not None and sl.error_kind in m.NONTERMINAL_ERRORS
    if scan or (sl is not None and sl.status == "failed" and not transient):
        add("core", [PageCard(n, "当前引擎不支持扫描页" if scan else "解析失败")])
        return _Boundary()
    if sl is None or transient:
        add("full", [], pending=True)
        return _Boundary(pending=True)

    blocks = chapter_blocks(meta, chapter, n, sl.blocks)
    body = [i for i, b in enumerate(blocks) if is_body_block(b)]
    original = [b for b in sl.blocks if is_body_block(b)]
    prefix = [Marker(n)]
    if (
        flagged(sl.signals)
        or (not blocks and not sl.blocks)
        or state in {"none", "unreliable"}
    ):
        prefix.append(Warning(n))
    items = [Paragraph([b]) if isinstance(b, m.ParagraphBlock) else b for b in blocks]
    if blocks and not body:
        return _Boundary(bridge=add("hold", prefix + items))
    head = tail = None
    if body and sl.signals:
        first, last = body[0], body[-1]
        if (
            sl.signals.starts_continuation
            and blocks[first] is original[0]
            and isinstance(items[first], Paragraph)
        ):
            head = first
        if (
            sl.signals.ends_open
            and blocks[last] is original[-1]
            and isinstance(items[last], Paragraph)
        ):
            tail = last

    if len(body) == 1 and (head is not None or tail is not None):
        hold = add("hold", prefix + items)
        return _Boundary(
            hold if head is not None else None, hold if tail is not None else None
        )
    end = tail if tail is not None else len(items)
    if head is not None:
        head_piece = add("head", prefix + items[: head + 1])
        middle = items[head + 1 : end]
    else:
        head_piece = None
        middle = prefix + items[:end]
    if middle:
        add("core", middle)
    return _Boundary(
        head_piece, add("tail", items[tail:]) if tail is not None else None
    )


def _merge(pieces, start, end):
    # The connection starts at an open tail and ends at a continuation head.
    # Preserve source order for all the floating material displaced by stitching.
    first = pieces[start].items
    start_at = next(
        i
        for i, item in enumerate(first)
        if isinstance(item, Paragraph) and is_body_block(item.parts[0])
    )
    before = first[:start_at]
    paragraph = first[start_at]
    parts = list(paragraph.parts)
    after = first[start_at + 1 :]
    for piece in pieces[start + 1 : end + 1]:
        for item in piece.items:
            if isinstance(item, Paragraph) and is_body_block(item.parts[0]):
                parts.extend(item.parts)
            elif isinstance(item, Marker):
                parts.append(item)
            else:
                after.append(item)
    return [*before, Paragraph(parts), *after]


def assemble_slots(
    meta: m.DocumentMeta,
    chapter: m.Chapter,
    slices: dict[int, m.Slice],
    index: TextLayerIndex | None,
    ns_by_page: dict[int, str],
    ocr_by_page: dict[int, bool],
) -> list[FinalizedItem | SegmentSlot]:
    """Assemble physical page intervals; namespace-specific assets render by page."""
    pieces = []
    boundaries = [_Boundary()]
    for n in range(chapter.start_page, chapter.end_page + 1):
        boundaries.append(
            _page_pieces(
                meta,
                chapter,
                n,
                slices.get(n),
                index,
                ocr_by_page.get(n, False),
                pieces,
            )
        )
    boundaries.append(_Boundary())

    connections = {}
    left = boundaries[0]
    bridges = []
    for right in boundaries[1:]:
        if right.bridge is not None:
            bridges.append(right.bridge)
            continue
        if (left.pending or left.tail is not None) and (
            right.pending or right.head is not None
        ):
            if left.pending or right.pending:
                for i in [left.tail, *bridges, right.head]:
                    if i is not None:
                        pieces[i].pending = True
            else:
                connections[left.tail] = right.head
        left, bridges = right, []

    items = []
    pending = []

    def flush():
        if pending:
            name = (
                pending[0].id
                if len(pending) == 1
                else f"seg-{pending[0].id}..{pending[-1].id}"
            )
            items.append(SegmentSlot(name, tuple(pending)))
            pending.clear()

    pos = 0
    while pos < len(pieces):
        end = pos
        while end in connections:
            end = connections[end]
        interval = pieces[pos : end + 1]
        if interval[0].kind == "full":
            flush()
            part = interval[0].slot_part()
            items.append(SegmentSlot(part.id, (part,)))
        elif any(p.pending for p in interval):
            pending.extend(p.slot_part() for p in interval)
        else:
            flush()
            items.extend(pieces[pos].items if pos == end else _merge(pieces, pos, end))
        pos = end + 1
    flush()
    return items


@dataclass(frozen=True)
class SlotReplacement:
    replace_slots: list[str]
    html: str


def _item_key(item):
    if isinstance(item, SegmentSlot):
        return ("slot", item.id)
    if isinstance(item, (Marker, PageCard, Warning)):
        return (type(item), item.page)
    if isinstance(item, Paragraph):
        return ("paragraph", item.parts[0].id)
    return ("block", item.id)


def compute_slot_diff(
    previous: list[FinalizedItem | SegmentSlot],
    current: list[FinalizedItem | SegmentSlot],
    render: Callable[[FinalizedItem | SegmentSlot], str],
) -> list[SlotReplacement]:
    """Use unchanged nodes as dividers and replace only contiguous old slots."""
    positions = {_item_key(item): i for i, item in enumerate(current)}
    result = []
    start = 0
    pending = []
    for item in previous:
        end = positions.get(_item_key(item))
        if end is None or current[end] != item:
            if not isinstance(item, SegmentSlot):
                raise ValueError(
                    "A finalized item changed within one render generation"
                )
            pending.append(item.id)
            continue
        if end < start or (start != end and not pending):
            raise ValueError("A finalized interval moved within one render generation")
        if pending:
            result.append(
                SlotReplacement(pending, "".join(render(n) for n in current[start:end]))
            )
            pending = []
        start = end + 1
    if start != len(current) and not pending:
        raise ValueError("New content has no replaceable slot")
    if pending:
        result.append(
            SlotReplacement(pending, "".join(render(n) for n in current[start:]))
        )
    return result


def join_runs(
    left: list[m.InlineRun],
    right: list[m.InlineRun],
    index: TextLayerIndex | None,
    pages: tuple[int, int],
):
    """Return copies so a chapter render never modifies a cached slice."""
    a, b = plain(left), plain(right)
    word = re.search(r"([^\W\d_]+)-$", a)
    suffix = re.match(r"([^\W\d_]+)", b)
    if word and suffix and suffix[1][0].islower():
        compound = (word[0] + suffix[0]).casefold()
        if (
            index
            and all(index.states[n - 1] == "ok" for n in pages)
            and compound not in index.compounds
            and isinstance(left[-1], m.TextRun)
        ):
            left[-1] = left[-1].model_copy(update={"text": left[-1].text[:-1]})
        return ""
    return (
        ""
        if not a or not b or a[-1].isspace() or b[0].isspace() or b[0] in ",.;:!?，。"
        else " "
    )
