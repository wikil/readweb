"""Bind PDF annotations to normalized inline text without editing formulas."""

import re
import unicodedata

from readweb.adapters.pdf.links import PdfLink
from readweb.core import models as m

_DELIMITERS = re.compile(r"\s+|\\[()[\]]|\\left\b|\\right\b|\$+")


def comparable(text):
    return _DELIMITERS.sub("", unicodedata.normalize("NFKC", text)).casefold()


def intersects(a: m.BBox, b: m.BBox) -> bool:
    cx, cy = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    return b[0] - 0.008 <= cx <= b[2] + 0.008 and b[1] - 0.008 <= cy <= b[3] + 0.008


def bind_links(
    raw: m.PageResult, run_lists: list[list[m.InlineRun]], links: list[PdfLink]
):
    for link in links:
        needle = comparable(link.text)
        if not needle:
            continue
        before, after = comparable(link.before), comparable(link.after)
        candidates = []
        for i, (block, runs) in enumerate(zip(raw.blocks, run_lists, strict=True)):
            if not runs or not intersects(link.bbox, block.bbox):
                continue
            values = [r.latex if isinstance(r, m.MathRun) else r.text for r in runs]
            normalized = [comparable(value) for value in values]
            text = "".join(normalized)
            for match in re.finditer(rf"(?={re.escape(needle)})", text):
                start, end = match.start(), match.start() + len(needle)
                # A coincidental substring of a longer word is ambiguous.
                spans = locate(runs, values, normalized, start, end)
                if spans is None:
                    continue
                score = sum(
                    (
                        bool(before) and text[:start].endswith(before),
                        bool(after) and text[end:].startswith(after),
                    )
                )
                candidates.append((score, i, spans))
        if not candidates:
            continue
        best = max(c[0] for c in candidates)
        matches = [(i, spans) for score, i, spans in candidates if score == best]
        if len(matches) == 1:
            i, spans = matches[0]
            replace_runs(run_lists[i], spans, link)


def locate(runs, values, normalized, start, end):
    spans = []
    offset = 0
    for i, (run, value, text) in enumerate(zip(runs, values, normalized, strict=True)):
        a, b = max(start - offset, 0), min(end - offset, len(text))
        offset += len(text)
        if a >= b:
            continue
        if isinstance(run, m.MathRun):
            outside = text[:a] + text[b:]
            short_reference = re.fullmatch(r"\d{1,5}[a-z]?", text[a:b]) and all(
                c in "[]()" for c in outside
            )
            if run.href or run.pdf_target or (outside and not short_reference):
                return None
            spans.append((i, 0, len(value)))
            continue
        if isinstance(run, m.RefRun) and (run.target or run.pdf_target):
            return None
        if isinstance(run, m.TextRun) and (run.href or run.pdf_target):
            return None
        # Delimiters rarely occur in parsed prose. Require an exact reversible projection.
        positions = [j for j, c in enumerate(value) for _ in comparable(c)]
        if len(positions) != len(text):
            return None
        left, right = positions[a], positions[b - 1] + 1
        if (
            (left and value[left - 1].isalnum() and value[left].isalnum())
            or (
                right < len(value)
                and value[right - 1].isalnum()
                and value[right].isalnum()
            )
            or (isinstance(run, m.RefRun) and (left, right) != (0, len(value)))
        ):
            return None
        spans.append((i, left, right))
    return spans


def replace_runs(runs, spans, link: PdfLink):
    first, last = spans[0][0], spans[-1][0]
    offsets = {i: (left, right) for i, left, right in spans}
    result = []
    for i in range(first, last + 1):
        run = runs[i]
        href_field = "target" if isinstance(run, m.RefRun) else "href"
        target = {"pdf_target": link.target, href_field: link.uri}
        if isinstance(run, m.TextRun):
            left, right = offsets.get(i, (0, len(run.text)))
            if i > first:
                left = 0
            if i < last:
                right = len(run.text)
            if left:
                result.append(run.model_copy(update={"text": run.text[:left]}))
            result.append(
                run.model_copy(update={**target, "text": run.text[left:right]})
            )
            if right < len(run.text):
                result.append(run.model_copy(update={"text": run.text[right:]}))
        else:
            result.append(run.model_copy(update=target))
    runs[first : last + 1] = result
