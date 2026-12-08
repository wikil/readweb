import json
import logging
import re
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Literal

from filelock import FileLock
from pydantic import BaseModel

from readweb.core.language import detect, slice_language
from readweb.core.models import BBox, DocumentMeta, Slice
from readweb.core.store import write_model

from .adapter import background_pages, check_scan, page_region, probe

State = Literal["none", "ok", "unreliable"]
VERSION = "3"
LANGUAGE_SAMPLE_PAGE_LIMIT = 24
logger = logging.getLogger(__name__)


class TextLayerIndex(BaseModel):
    version: str = VERSION
    states: list[State]
    repeated: set[str]
    compounds: set[str]
    chapter_languages: dict[str, str] = {}
    starts_continuation: list[bool] = []


def confidence(text: str) -> State:
    chars = "".join(text.split())
    if not chars:
        return "none"
    bad = sum(
        unicodedata.category(c) in {"Co", "Cn", "Cc", "Cs"} or c == "�" for c in chars
    )
    return "unreliable" if bad / len(chars) > 0.035 else "ok"


def pattern(text: str, band: str) -> str:
    return band + ":" + re.sub(r"\d+", "#", " ".join(text.casefold().split()))


def band_for(box: BBox) -> str | None:
    return "top" if box[3] <= 0.10 else "bottom" if box[1] >= 0.90 else None


def sample_chapter_languages(
    path: Path, meta: DocumentMeta, should_stop=None
) -> dict[str, str]:
    """Sample distinct pages within a document-wide text extraction budget."""
    counts = Counter(
        n for c in meta.chapters for n in range(c.start_page, c.end_page + 1)
    )
    anchors = {
        c.slug: sorted(
            range(c.start_page, c.end_page + 1), key=lambda n: (counts[n] > 1, n)
        )[:2]
        for c in meta.chapters
    }
    sampled: set[int] = set()
    samples: dict[int, str] = {}
    has_text = False
    recovering = False

    def visit(doc, i):
        nonlocal has_text
        sampled.add(i + 1)
        try:
            with closing(doc[i]) as page, closing(page.get_textpage()) as layer:
                text = layer.get_text_bounded(errors="replace").strip()
        except Exception:
            logger.warning(
                "Language sample unavailable on page %d", i + 1, exc_info=True
            )
            return
        if text:
            has_text = True
            if confidence(text) == "ok":
                samples[i + 1] = " ".join(text[:800].split())
            if recovering:
                return False

    def read_pages(pages: set[int]) -> None:
        remaining = LANGUAGE_SAMPLE_PAGE_LIMIT - len(sampled)
        if remaining <= 0:
            return
        candidates = sorted(pages - sampled)
        if len(candidates) > remaining:
            candidates = [
                candidates[i * len(candidates) // remaining] for i in range(remaining)
            ]
        if candidates:
            background_pages(
                path, visit, should_stop, indices=[n - 1 for n in candidates]
            )

    read_pages({pages[0] for pages in anchors.values()})
    detected = {
        slug: detect(samples.get(pages[0], "")[:330]) for slug, pages in anchors.items()
    }
    supplemental = {
        pages[1]
        for slug, pages in anchors.items()
        if len(pages) == 2 and not detected[slug]
    }
    if supplemental:
        read_pages(supplemental)
        for slug, pages in anchors.items():
            if not detected[slug] and len(pages) == 2:
                detected[slug] = detect(
                    " ".join(samples.get(n, "") for n in pages)[:480]
                )
    if not has_text:
        # A sampled blank page does not establish that the entire book is scanned.
        recovering = True
        read_pages(set(range(1, meta.page_count + 1)))
    check_scan(should_stop)
    majority = Counter(lang for lang in detected.values() if lang).most_common(1)
    fallback = majority[0][0] if majority else detect(" ".join(samples.values())[:800])
    if not fallback and has_text:
        fallback = "und"
    return {slug: language or fallback for slug, language in detected.items()}


def probe_with_languages(
    path: Path, digest: str, title: str, max_pages: int | None = None
) -> DocumentMeta:
    meta = probe(path, digest, title, max_pages)
    meta.chapter_languages = sample_chapter_languages(path, meta)
    return meta


def language_for_chapter(
    meta: DocumentMeta, slug: str, index: TextLayerIndex | None
) -> str:
    return meta.chapter_languages.get(slug) or (
        index.chapter_languages.get(slug, "") if index else ""
    )


def build(
    path: Path, meta: DocumentMeta | None = None, should_stop=None
) -> TextLayerIndex:
    states, compounds, freq = [], set(), Counter()
    starts = []

    def visit(doc, i):
        try:
            with closing(doc[i]) as page, closing(page.get_textpage()) as layer:
                text = layer.get_text_bounded(errors="replace")
                state = confidence(text)
                seen = set()
                if state == "ok":
                    for band, rect in [
                        ("top", (0, 0, 1, 0.10)),
                        ("bottom", (0, 0.90, 1, 1)),
                    ]:
                        for line in layer.get_text_bounded(
                            *page_region(page, rect)
                        ).splitlines():
                            stripped = line.strip()
                            if stripped and re.search(r"[^\W\d_]", stripped):
                                seen.add(pattern(stripped, band))
        except Exception:
            logger.warning("Text layer unavailable on page %d", i + 1, exc_info=True)
            states.append("unreliable")
            starts.append(False)
            return
        states.append(state)
        first = text.lstrip()[:1] if state == "ok" else ""
        starts.append(bool(first and (first.islower() or first in ",;，、(")))
        if state == "ok":
            compounds.update(
                w.casefold() for w in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)+", text)
            )
            freq.update(seen)

    background_pages(path, visit, should_stop)
    languages = {}
    if meta:
        languages = meta.chapter_languages or sample_chapter_languages(
            path, meta, should_stop
        )
    return TextLayerIndex(
        states=states,
        compounds=compounds,
        repeated={s for s, v in freq.items() if v >= max(2, min(5, len(states) * 0.2))},
        chapter_languages=languages,
        starts_continuation=starts,
    )


def load(directory: Path) -> TextLayerIndex | None:
    try:
        data = json.loads((directory / "textlayer.json").read_bytes())
        if isinstance(data, dict) and data.get("version") == VERSION:
            return TextLayerIndex.model_validate(data)
    except (FileNotFoundError, ValueError):
        pass
    return None


def ensure(
    directory: Path, meta: DocumentMeta | None = None, should_stop=None
) -> TextLayerIndex:
    check_scan(should_stop)
    if (cached := load(directory)) is not None and len(
        cached.starts_continuation
    ) == len(cached.states):
        return cached
    path = directory / "textlayer.json"
    with FileLock(directory / ".textlayer.lock"):
        if (cached := load(directory)) is not None and len(
            cached.starts_continuation
        ) == len(cached.states):
            return cached
        if meta is None and (directory / "meta.json").is_file():
            meta = DocumentMeta.model_validate_json(
                (directory / "meta.json").read_bytes()
            )
        built = build(directory / "source.pdf", meta, should_stop)
        if cached:
            for slug, language in cached.chapter_languages.items():
                if language and not built.chapter_languages.get(slug):
                    built.chapter_languages[slug] = language
        check_scan(should_stop)
        write_model(path, built)
        return built


def record_ocr_language(
    directory: Path, meta: DocumentMeta, index: TextLayerIndex, sl: Slice
):
    chapters = [
        c
        for c in meta.chapters
        if c.start_page <= sl.index <= c.end_page
        and not index.chapter_languages.get(c.slug)
        and all(
            state == "none" for state in index.states[c.start_page - 1 : c.end_page]
        )
    ]
    if not chapters or not (language := slice_language(sl)):
        return
    with FileLock(directory / ".textlayer.lock"):
        current = load(directory)
        if current is not None:
            changed = False
            for c in chapters:
                if not current.chapter_languages.get(c.slug):
                    current.chapter_languages[c.slug] = language
                    changed = True
            if changed:
                write_model(directory / "textlayer.json", current)
