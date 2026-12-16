import re
from html import escape, unescape
from urllib.parse import urlsplit

from .models import InlineRun, MathRun, TextRun

_CURRENCY_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?[kKmMbBtT]?(?=(?:\s|$|[.,;:!?-]))")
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


# A second LaTeX opening quote must not close a code span across prose.
_CODE = re.compile(r"(?<![\\`\w])(`+)(?!`)(?:(?!\n\n).)*?(?<![`\s])\1(?![`\w])", re.S)
_DOLLAR = re.compile(r"(?<!\\)\$\$?")
_PAREN = r"(?<!\\)\\\((.*?)(?<!\\)\\\)"
_EXPLICIT = re.compile(_PAREN, re.S)
_WITH_EQ = re.compile(_PAREN + r"|<eq>(.*?)</eq>", re.S)


def _dollar_spans(text: str, *, tighten: bool) -> list[tuple[int, int, str]] | None:
    """Use the same price and pairing rules for OCR cleanup and rendering."""
    spans: list[tuple[int, int, str]] = []
    markers = list(_DOLLAR.finditer(text))
    i = 0
    while i < len(markers):
        op = markers[i]
        close = markers[i + 1] if i + 1 < len(markers) else None
        i += 1
        body = text[op.end() : close.start() if close else None]
        value = body.strip()
        if op.group() == "$":
            # A price consumes only its own dollar. The next one may open math.
            price = _CURRENCY_RE.match(value)
            if price and (
                not close
                or close.group() != "$"
                or value.endswith(("-", "–", "—"))
                or ("\\" not in value and _PROSE_WORD_RE.search(value))
                or re.match(r"\s*\d", text[close.end() :])
            ):
                continue
            if (
                op.start()
                and text[op.start() - 1].isdigit()
                and (not body or body[0].isspace())
            ):
                continue
        if not close or close.group() != op.group() or not value or "\n\n" in body:
            if tighten:
                continue
            return None
        if body != value:
            if not tighten:
                return None
            # Do not join prose or shell variables across a one-sided space.
            if (
                op.group() != "$"
                or body[0].isspace() != body[-1].isspace()
                or text[close.end() : close.end() + 1].isalnum()
            ):
                continue
        spans.append((op.start(), close.end(), value))
        i += 1
    return spans


def split_math(text: str) -> list[InlineRun]:
    """Treat ambiguous or unmatched dollar delimiters as literal prose."""
    plain: list[InlineRun] = [TextRun(text=text)]
    if "$" not in text:
        return plain
    result: list[InlineRun] = []
    start = offset = 0
    for code in [*_CODE.finditer(text), None]:
        end = code.start() if code else len(text)
        spans = _dollar_spans(text[offset:end], tighten=False)
        if spans is None:
            return plain
        for left, right, latex in spans:
            if start < offset + left:
                result.append(TextRun(text=text[start : offset + left]))
            result.append(MathRun(latex=latex))
            start = offset + right
        if code:
            offset = code.end()
    if start < len(text):
        result.append(TextRun(text=text[start:]))
    return result


def _tighten_dollars(text: str) -> str:
    parts: list[str] = []
    start = 0
    for left, right, value in _dollar_spans(text, tighten=True) or ():
        if text.startswith("$$", left):
            continue
        parts.extend((text[start:left], f"${value}$"))
        start = right
    return "".join([*parts, text[start:]])


def normalize_math_delimiters(
    text: str, *, convert_eq_tags: bool = False, in_table: bool = False
) -> str:
    """Protect code and explicit math before interpreting ambiguous dollars."""
    explicit = _WITH_EQ if convert_eq_tags else _EXPLICIT
    parts: list[str] = []
    start = 0
    for code in [*_CODE.finditer(text), None]:
        end = code.start() if code else len(text)
        for match in explicit.finditer(text, start, end):
            parts.append(_tighten_dollars(text[start : match.start()]))
            body = match[1] if match[1] is not None else match[2]
            value = body.strip()
            if not value or "\n\n" in body:
                parts.append(match[0])
            else:
                if in_table:
                    # The HTML sanitizer must see text, never a tag inside TeX.
                    value = escape(unescape(value), quote=False)
                value = re.sub(r"(?<!\\)\$", r"\\$", value)
                parts.append(f"${value}$")
            start = match.end()
        parts.append(_tighten_dollars(text[start:end]))
        if code:
            parts.append(code[0])
            start = code.end()
    return "".join(parts)


def strip_display_math(text: str) -> str:
    value = text.strip()
    for left, right in ((r"\[", r"\]"), ("$$", "$$")):
        if value.startswith(left) and value.endswith(right):
            value = value[len(left) : -len(right)].strip()
            break
    return re.sub(r"\\tag\s+\{", r"\\tag{", value)
