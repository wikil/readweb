import re
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Literal

import pypdfium2 as pdf
from filelock import FileLock
from pydantic import BaseModel

from readweb.core.models import BBox
from readweb.core.store import write_model

from .adapter import PDF_LOCK, page_region

State = Literal["none", "ok", "unreliable"]
VERSION = "2"


class TextLayerIndex(BaseModel):
    version: str = VERSION
    states: list[State]
    repeated: set[str]
    compounds: set[str]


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


def build(path: Path) -> TextLayerIndex:
    states, compounds, freq = [], set(), Counter()
    with PDF_LOCK, pdf.PdfDocument(path) as doc:
        for i in range(len(doc)):
            with closing(doc[i]) as page, closing(page.get_textpage()) as layer:
                text = layer.get_text_bounded(errors="replace")
                state = confidence(text)
                states.append(state)
                if state != "ok":
                    continue
                compounds.update(
                    w.casefold() for w in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)+", text)
                )
                seen = set()
                for band, rect in [
                    ("top", (0, 0, 1, 0.10)),
                    ("bottom", (0, 0.90, 1, 1)),
                ]:
                    for line in layer.get_text_bounded(
                        *page_region(page, rect)
                    ).splitlines():
                        stripped = line.strip()
                        # Ignore pure-number axis ticks / table numbers in the margin band.
                        if stripped and re.search(r"[^\W\d_]", stripped):
                            seen.add(pattern(stripped, band))
                freq.update(seen)
    return TextLayerIndex(
        states=states,
        compounds=compounds,
        repeated={s for s, v in freq.items() if v >= max(2, min(5, len(states) * 0.2))},
    )


def ensure(directory: Path) -> TextLayerIndex:
    path = directory / "textlayer.json"
    with FileLock(directory / ".textlayer.lock"):
        if path.exists():
            cached = TextLayerIndex.model_validate_json(path.read_bytes())
            if cached.version == VERSION:
                return cached
        built = build(directory / "source.pdf")
        write_model(path, built)
        return built
