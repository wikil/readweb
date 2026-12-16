import re
from hashlib import sha256

from readweb.core.config import DEFAULT_OXR_URL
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

ENDPOINT = DEFAULT_OXR_URL
LABELS = {
    "Text": L.TEXT,
    "Title": L.TITLE,
    "Picture": L.PICTURE,
    "Formula": L.FORMULA,
    "Caption": L.CAPTION,
    "Table": L.TABLE,
    "Code": L.CODE,
    "List-item": L.LIST_ITEM,
    "Footnote": L.FOOTNOTE,
    "Reference": L.REFERENCE,
    "Page-header": L.PAGE_HEADER,
    "Page-footer": L.PAGE_FOOTER,
    "Document-index": L.DOCUMENT_INDEX,
}


def decode(data: dict) -> list[RawBlock]:
    if not isinstance(data, dict) or "code" not in data:
        raise RemoteError("Invalid OXR response")
    if data["code"] != 0:
        raise RemoteError("OXR returned an unsuccessful response", "config")
    pages = data["data"]["result"]["outputs"]["json"]["pages"]
    if len(pages) != 1:
        raise ValueError("Expected exactly one OXR page")
    page = pages[0]
    w, h = page["page_size"]["w"], page["page_size"]["h"]
    result = []
    for b in page["blocks"]:
        label = LABELS.get(b["type"], L.UNKNOWN)
        value = b.get("content") or ""
        x, y, r, t = b["bbox"]
        box = (max(0.0, x / w), max(0.0, y / h), min(1.0, r / w), min(1.0, t / h))
        if not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
            result.append(RawBlock(label=L.UNKNOWN, bbox=(0.0, 0.0, 1.0, 1.0)))
            continue
        if label == L.TEXT and re.fullmatch(r"\$\$.+\$\$", value.strip(), re.DOTALL):
            label = L.FORMULA
        result.append(
            RawBlock(
                label=label,
                bbox=box,
                runs=split_math(normalize_math_delimiters(value))
                if label not in {L.PICTURE, L.FORMULA, L.TABLE, L.CODE}
                else [],
                latex=strip_display_math(value) if label == L.FORMULA else None,
                code_text=value if label == L.CODE else None,
                table_html=normalize_math_delimiters(
                    value, convert_eq_tags=True, in_table=True
                )
                if label == L.TABLE and b.get("format") == "html"
                else None,
            )
        )
    return result


class OxrParser(RemoteParser):
    endpoint = "/parse/sync"

    def __init__(
        self,
        base_url: str = ENDPOINT,
        api_key: str | None = None,
        *,
        resolve_target: UrlResolver | None = None,
    ):
        super().__init__(base_url, api_key or "dummy", resolve_target)
        self.info = EngineInfo(
            name="oxr-api",
            version="1",
            compat_version="1",
            config_hash=sha256(
                (self.base_url + "|png2|header-footer|v1").encode()
            ).hexdigest(),
            remote=True,
            supports_ocr=True,
            privacy_notice=f"所选页面图像将发送到 {self.base_url}。免费服务可能将数据用于模型改进。",
        )

    def _page(self, path, number):
        with image(path, number) as page:
            return png_bytes(page)

    def _fields(self, png):
        return {
            "data": {
                "output_formats": "json",
                "api_key": self.api_key,
                "feature_config": '{"keep_header_footer":true}',
            },
            "files": {"file": ("page.png", png, "image/png")},
        }

    def _probe(self, data):
        return isinstance(data, dict) and data.get("code") == 0

    def _decode(self, data):
        blocks = decode(data)
        provenance = {
            k: str(v)
            for k, v in data["data"].get("metadata", {}).items()
            if k in {"model", "version", "processing_time_ms"}
        }
        return dict(
            blocks=blocks,
            provenance={"engine_version": self.info.version, **provenance},
        )
