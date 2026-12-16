"""DeepSeek single-image rich layout recognition."""

import json
import math
import re
from hashlib import sha256

import httpx

from readweb.core.inline import (
    normalize_math_delimiters,
    split_math,
    strip_display_math,
)
from readweb.core.models import RawLabel as L

from ..adapter import image
from ..http_guard import UrlResolver
from ..plugin_base import EngineInfo, RawBlock
from .remote import RemoteError, RemoteParser, png_bytes

DEFAULT_BASE_URL = "https://api.deepseek.com"
PURPOSE = "rich_layout_recognition"
LABELS = {
    "text": L.TEXT,
    "title": L.TITLE,
    "sub_title": L.SECTION_HEADER,
    "section_header": L.SECTION_HEADER,
    "image": L.PICTURE,
    "figure": L.PICTURE,
    "image_caption": L.CAPTION,
    "table_caption": L.CAPTION,
    "table": L.TABLE,
    "equation": L.FORMULA,
    "formula": L.FORMULA,
    "code": L.CODE,
    "list_item": L.LIST_ITEM,
    "page_footnote": L.FOOTNOTE,
    "footnote": L.FOOTNOTE,
    "page_header": L.PAGE_HEADER,
    "page_footer": L.PAGE_FOOTER,
    "page_number": L.PAGE_FOOTER,
    "reference": L.REFERENCE,
}
_MARK = re.compile(
    r"<[｜|]ref[｜|]>([^<]+)<[｜|]/ref[｜|]>\s*"
    r"<[｜|]box[｜|]>([^<]*)<[｜|]/box[｜|]>"
)
_ORPHAN = re.compile(r"<[｜|]/?(?:ref|box)[｜|]>")
_TRANSIENT = (
    "temporarily unavailable",
    "internal server error",
    "gateway_timeout_error",
    "did not finish",
)


def _envelope(encoded: str):
    boxes = json.loads(encoded)
    if not isinstance(boxes, list) or not boxes:
        return None
    x0 = y0 = 1.0
    x1 = y1 = 0.0
    for box in boxes:
        if (
            not isinstance(box, list)
            or len(box) != 4
            or not all(type(v) in (int, float) and math.isfinite(v) for v in box)
        ):
            return None
        left, top, right, bottom = (min(1.0, max(0.0, v / 1000)) for v in box)
        if left >= right or top >= bottom:
            return None
        x0, y0 = min(x0, left), min(y0, top)
        x1, y1 = max(x1, right), max(y1, bottom)
    return x0, y0, x1, y1


def _fallback() -> RawBlock:
    return RawBlock(label=L.UNKNOWN, bbox=(0, 0, 1, 1))


def decode(text: str) -> list[RawBlock]:
    # A marked block owns text through the next marker, including line breaks.
    marks = list(_MARK.finditer(text))
    blocks = []
    if not marks:
        return [_fallback()]
    if text[: marks[0].start()].strip():
        blocks.append(_fallback())
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[mark.end() : end]
        label = LABELS.get(mark[1].strip().lower(), L.UNKNOWN)
        # Keep the valid prefix if a later marker lost its coordinates.
        orphan = _ORPHAN.search(body)
        content = body[: orphan.start() if orphan else None].strip()
        # Images have no text payload. A following line can otherwise vanish
        # when a final text marker is missing altogether.
        trailing = label == L.PICTURE and "\n" in body.rstrip() and bool(content)
        try:
            box = _envelope(mark[2])
        except (ValueError, OverflowError, RecursionError):
            box = None
        if not box:
            blocks.append(_fallback())
            continue
        block = RawBlock(label=label, bbox=box)
        if label == L.TABLE:
            block.table_html = normalize_math_delimiters(
                content, convert_eq_tags=True, in_table=True
            )
        elif label == L.FORMULA:
            block.latex = strip_display_math(content)
        elif label == L.CODE:
            block.code_text = content
        elif label not in {L.PICTURE, L.UNKNOWN}:
            block.runs = split_math(
                normalize_math_delimiters(content, convert_eq_tags=True)
            )
        blocks.append(block)
        if orphan or trailing:
            blocks.append(_fallback())
    return blocks


class DeepSeekOcrParser(RemoteParser):
    endpoint = "/v1/tools/ocr"
    timeout = httpx.Timeout(190.0, connect=10.0)

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None = None,
        *,
        resolve_target: UrlResolver | None = None,
    ):
        super().__init__(base_url, api_key, resolve_target)
        self.info = EngineInfo(
            name="deepseek-ocr",
            version="1",
            compat_version="1",
            config_hash=sha256(
                f"{self.base_url}|{PURPOSE}|png2|v1".encode()
            ).hexdigest(),
            remote=True,
            supports_ocr=True,
            privacy_notice=f"所选页面图像将发送到 {self.base_url}（DeepSeek OCR API，官方按成功页数计费 1.5 元/千页；文件不存入 Files API、不用于对话模型）。",
        )

    def _target(self):
        if not self.api_key or not self.api_key.strip():
            raise RemoteError("Missing DeepSeek API key", "config")
        return super()._target()

    def _page(self, path, number):
        with image(path, number) as page:
            return png_bytes(page)

    def _fields(self, png):
        return {
            "headers": {"Authorization": f"Bearer {self.api_key}"},
            "data": {"purpose": PURPOSE},
            "files": {"file": ("page.png", png, "image/png")},
        }

    def _decode(self, data):
        if isinstance(data, dict) and data.get("error") is not None:
            detail = str(data["error"]).lower()
            transient = any(term in detail for term in _TRANSIENT)
            raise RemoteError(
                "OCR service error", "transient" if transient else "fatal"
            )
        pages = data.get("pages") if isinstance(data, dict) else None
        if (
            not isinstance(pages, list)
            or len(pages) != 1
            or not isinstance(pages[0], dict)
        ):
            raise RemoteError("Expected exactly one OCR page")
        page = pages[0]
        reason = page.get("finish_reason")
        if reason != "stop":
            reason = reason if reason in ("length", "content_filter") else "unknown"
            raise RemoteError(f"OCR output truncated (finish_reason={reason})")
        if not isinstance(page.get("text"), str):
            raise RemoteError("Expected OCR page text")
        usage = data.get("usage") or {}
        provenance = {"engine_version": self.info.version, "purpose": PURPOSE}
        if data.get("id"):
            provenance["request_id"] = str(data["id"])
        if isinstance(usage, dict):
            for key in ("input_tokens", "output_tokens"):
                if key in usage:
                    provenance[key] = str(usage[key])
        return dict(blocks=decode(page["text"]), provenance=provenance)
