"""Assemble visible chapter ranges and resolve contiguous paragraph runs before rendering."""

import re
from dataclasses import dataclass, field

from readweb.adapters.pdf.textlayer import TextLayerIndex
from readweb.core import models as m
from readweb.pipeline.normalize import (
    flagged,
    heading_matches,
    is_body_block,
    plain,
)


@dataclass
class Marker:
    page: int


@dataclass
class Paragraph:
    parts: list[m.ParagraphBlock | Marker] = field(default_factory=list)
    held_at: int | None = None


@dataclass
class Placeholder:
    page: int
    reason: str
    held: list[m.ParagraphBlock] = field(default_factory=list)


@dataclass
class Warning:
    page: int


def chapter_blocks(meta, chapter, page, blocks):
    shared = [c for c in meta.chapters if c.start_page <= page <= c.end_page]
    if len(shared) == 1:
        return blocks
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
    idx = shared.index(chapter)
    return blocks[cuts[idx] : cuts[idx + 1]]


def assemble(
    meta: m.DocumentMeta,
    chapter: m.Chapter,
    slices: dict[int, m.Slice],
    index: TextLayerIndex | None,
    ocr: bool,
):

    stream = []
    placeholders = {}
    paragraphs = {}
    boundaries = {}
    float_only = set()
    for n in range(chapter.start_page, chapter.end_page + 1):
        sl = slices.get(n)
        scan = index is not None and index.states[n - 1] == "none" and not ocr
        if not sl or sl.status == "failed" or scan:
            reason = (
                "当前引擎不支持扫描页" if scan else "解析失败" if sl else "本页尚未解析"
            )
            placeholder = Placeholder(n, reason)
            placeholders[n] = placeholder
            stream.extend([Marker(n), placeholder])
            continue
        blocks = chapter_blocks(meta, chapter, n, sl.blocks)
        if not blocks and sl.blocks:
            continue
        stream.append(Marker(n))
        if flagged(sl.signals) or not blocks or index and index.states[n - 1] != "ok":
            stream.append(Warning(n))
        body = [b for b in blocks if is_body_block(b)]
        original = [b for b in sl.blocks if is_body_block(b)]
        if not body and blocks:
            float_only.add(n)
        if body and sl.signals:
            first = (
                body[0]
                if sl.signals.starts_continuation
                and body[0] is original[0]
                and isinstance(body[0], m.ParagraphBlock)
                else None
            )
            last = (
                body[-1]
                if sl.signals.ends_open
                and body[-1] is original[-1]
                and isinstance(body[-1], m.ParagraphBlock)
                else None
            )
            boundaries[n] = (first, last)
        for b in blocks:
            if isinstance(b, m.ParagraphBlock):
                group = Paragraph([b])
                paragraphs[b.id] = group
                stream.append(group)
            else:
                stream.append(b)
    merged_markers = {}
    for n, (first, last) in boundaries.items():
        if first:
            prev_page = n - 1
            while prev_page in float_only:
                prev_page -= 1
            prev = boundaries.get(prev_page, (None, None))[1]
            group = paragraphs[first.id]
            if prev:
                parent = paragraphs[prev.id]
                parent.parts.extend([Marker(n), first])
                group.parts.clear()
                paragraphs[first.id] = parent
                merged_markers[n] = parent
            elif (
                prev_page in placeholders
                and placeholders[prev_page].reason == "本页尚未解析"
            ):
                group.held_at = prev_page
        if last:
            next_page = n + 1
            while next_page in float_only:
                next_page += 1
            if (
                next_page in placeholders
                and placeholders[next_page].reason == "本页尚未解析"
            ):
                group = paragraphs[last.id]
                group.held_at = group.held_at or next_page
    for item in stream:
        if isinstance(item, Paragraph) and item.held_at:
            placeholders[item.held_at].held.extend(
                p for p in item.parts if isinstance(p, m.ParagraphBlock)
            )
    return [
        item
        for item in stream
        if not (
            isinstance(item, Paragraph)
            and (not item.parts or item.held_at)
            or isinstance(item, Marker)
            and item.page in merged_markers
            and not merged_markers[item.page].held_at
        )
    ]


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
