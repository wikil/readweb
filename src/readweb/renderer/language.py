"""Identify prose language for browser translation when the PDF has no language tag."""

from functools import lru_cache

from langdetect import DetectorFactory, LangDetectException, detect_langs

from readweb.core.models import ParagraphBlock, TextRun

DetectorFactory.seed = 0


@lru_cache(maxsize=128)
def detect(sample: str) -> str:
    if len(sample) < 50:
        return ""
    try:
        best = detect_langs(sample)[0]
    except LangDetectException:
        return ""
    return best.lang if best.prob >= 0.90 else ""


def chapter_language(slices):
    parts = []
    length = 0
    for sl in slices.values():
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
