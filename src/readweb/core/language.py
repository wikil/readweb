"""Identify prose language for browser translation when the PDF has no language tag."""

from functools import lru_cache
from threading import Lock
from typing import Protocol, cast

from langdetect import DetectorFactory, LangDetectException, detect_langs  # pyright: ignore[reportMissingTypeStubs, reportUnknownVariableType]

from readweb.core.models import ParagraphBlock, Slice, TextRun

DetectorFactory.seed = 0
_detect_lock = Lock()


class _Language(Protocol):
    lang: str
    prob: float


@lru_cache(maxsize=128)
def detect(sample: str) -> str:
    if len(sample) < 50:
        return ""
    try:
        with _detect_lock:
            best = cast(_Language, detect_langs(sample)[0])
    except LangDetectException:
        return ""
    return best.lang if best.prob >= 0.90 else ""


def slice_language(sl: Slice) -> str:
    parts: list[str] = []
    length = 0
    for block in sl.blocks:
        if isinstance(block, ParagraphBlock):
            text = "".join(
                r.text for r in block.runs if isinstance(r, TextRun) and not r.code
            )
            parts.append(text)
            length += len(text)
            if length >= 800:
                return detect(" ".join(parts)[:800])
    return detect(" ".join(parts))
