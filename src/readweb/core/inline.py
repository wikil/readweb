import re
from urllib.parse import urlsplit

from .models import InlineRun, MathRun, TextRun

_CURRENCY_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?(?=(?:\s|$|[.,;:!?-]))")
_PROSE_WORD_RE = re.compile(r"(?<!\\)\b[A-Za-z]{2,}\b")


def safe_href(value: str | None) -> str | None:
    if not value or any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value:
        return None
    if value.startswith("#"):
        return value
    try:
        url = urlsplit(value)
        if (url.scheme in {"https", "http"} and url.hostname) or (
            url.scheme == "mailto" and url.path
        ):
            return value
    except ValueError:
        pass
    return None


def _looks_like_currency(text: str, op_end: int, close_start: int | None) -> bool:
    """Return True when a leading '$<digits>' looks like a literal currency amount."""
    if not _CURRENCY_RE.match(text[op_end:]):
        return False
    if close_start is None:
        return True
    span = text[op_end:close_start]
    if not span or span != span.strip() or "\n\n" in span:
        return True
    if "\\" in span:
        return False
    # Range like "$5-$10": ends with a dash/hyphen right before another digit.
    if span.endswith(("-", "–", "—")):
        return True
    # Math like "$1, 2, 3$" or "$3.2 + x$" has no unescaped multi-letter prose words;
    # currency spans like "$5 and $3.2" or "$5 million ... $" contain prose words.
    return bool(_PROSE_WORD_RE.search(span))


def split_math(text: str) -> list[InlineRun]:
    """Treat ambiguous or unmatched dollar delimiters as literal prose."""
    plain: list[InlineRun] = [TextRun(text=text)]
    if not text or "$" not in text:
        return plain
    result: list[InlineRun] = []
    start = 0
    delimiters = list(re.finditer(r"(?<!\\)\$\$?", text))
    i = 0
    while i < len(delimiters):
        op = delimiters[i]
        close = delimiters[i + 1] if i + 1 < len(delimiters) else None
        if op.group() == "$" and _looks_like_currency(
            text, op.end(), close.start() if close and close.group() == "$" else None
        ):
            i += 1
            continue
        if close is None:
            return plain
        latex = text[op.end() : close.start()]
        if (
            op.group() != close.group()
            or not latex
            or latex != latex.strip()
            or "\n\n" in latex
        ):
            return plain
        if start < op.start():
            result.append(TextRun(text=text[start : op.start()]))
        result.append(MathRun(latex=latex))
        start = close.end()
        i += 2
    if start < len(text):
        result.append(TextRun(text=text[start:]))
    return result
