import re
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import monotonic

from readweb.core.inline import split_math
from readweb.core.models import RawLabel as L

from ..adapter import image
from ..plugin_base import BasePdfParser, EngineInfo, PageResult, RawBlock

ENDPOINT = "https://free-oxr.somark.cn/api/v1"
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
    if data.get("code") != 0:
        raise ValueError("OXR returned an unsuccessful response")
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
                runs=split_math(value)
                if label not in {L.PICTURE, L.FORMULA, L.TABLE, L.CODE}
                else [],
                latex=value.strip().removeprefix("$$").removesuffix("$$")
                if label == L.FORMULA
                else None,
                code_text=value if label == L.CODE else None,
                table_html=value
                if label == L.TABLE and b.get("format") == "html"
                else None,
            )
        )
    return result


class OxrParser(BasePdfParser):
    def __init__(self, base_url: str = ENDPOINT, api_key: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or "dummy"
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

    def load(self):
        import httpx

        self.client = httpx.Client(timeout=httpx.Timeout(90, connect=10))

    def close(self):
        self.client.close()

    def parse_page(self, pdf_path: Path, page_num: int) -> PageResult:
        start = monotonic()
        requested = datetime.now(UTC)
        try:
            buf = BytesIO()
            image(pdf_path, page_num).save(buf, "PNG")
            res = self.client.post(
                self.base_url + "/parse/sync",
                data={
                    "output_formats": "json",
                    "api_key": self.api_key,
                    "feature_config": '{"keep_header_footer":true}',
                },
                files={"file": ("page.png", buf.getvalue(), "image/png")},
            )
            res.raise_for_status()
            data = res.json()
            blocks = decode(data)
            provenance = {
                k: str(v)
                for k, v in data["data"].get("metadata", {}).items()
                if k in {"model", "version", "processing_time_ms"}
            }
            return PageResult(
                page_num=page_num,
                status="ok",
                blocks=blocks,
                requested_at=requested,
                elapsed_ms=int(1000 * (monotonic() - start)),
                provenance={"engine_version": self.info.version, **provenance},
            )
        except Exception as exc:
            return PageResult(
                page_num=page_num,
                status="failed",
                error=str(exc),
                requested_at=requested,
                elapsed_ms=int(1000 * (monotonic() - start)),
            )
