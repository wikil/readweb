import re
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import monotonic

from readweb.core.config import DEFAULT_OXR_URL
from readweb.core.inline import split_math
from readweb.core.models import RawLabel as L

from ..adapter import image
from ..plugin_base import (
    BasePdfParser,
    EngineInfo,
    EngineUnavailable,
    PageResult,
    RawBlock,
)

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


class OXRConfigError(Exception):
    pass


type RequestTarget = tuple[str, dict[str, str], dict[str, str]]


def decode(data: dict) -> list[RawBlock]:
    if data["code"] != 0:
        raise OXRConfigError("OXR returned an unsuccessful response")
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
    def __init__(
        self,
        base_url: str = ENDPOINT,
        api_key: str | None = None,
        *,
        resolve_target: Callable[[str], RequestTarget] | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or "dummy"
        self.resolve_target = resolve_target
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
        try:
            import httpx
        except ImportError as exc:
            raise EngineUnavailable("请安装 remote 依赖组以使用 OXR") from exc

        self.client = httpx.Client(
            timeout=httpx.Timeout(90, connect=10), trust_env=False
        )

    def close(self):
        if hasattr(self, "client"):
            self.client.close()

    def _target(self) -> RequestTarget:
        if not self.resolve_target:
            return self.base_url + "/parse/sync", {}, {}
        try:
            return self.resolve_target(self.base_url)
        except (OSError, ValueError) as exc:
            raise OXRConfigError("OXR endpoint could not be validated") from exc

    def _request_data(self, pdf_path: Path, page_num: int):
        with image(pdf_path, page_num) as page, BytesIO() as buffer:
            page.save(buffer, "PNG")
            return {
                "data": {
                    "output_formats": "json",
                    "api_key": self.api_key,
                    "feature_config": '{"keep_header_footer":true}',
                },
                "files": {"file": ("page.png", buffer.getvalue(), "image/png")},
            }

    def _decoded(self, response, page_num, requested, start):
        response.raise_for_status()
        data = response.json()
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

    def _failed(self, exc, page_num, requested, start):
        import httpx

        kind = "fatal"
        retry_after = None
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            if status == 429:
                kind = "rate_limited"
                value = exc.response.headers.get("Retry-After", "")
                if value.isdecimal() and len(value) <= 10:
                    retry_after = float(value)
                else:
                    try:
                        retry_at = parsedate_to_datetime(value)
                        retry_after = max(
                            0.0, (retry_at - datetime.now(UTC)).total_seconds()
                        )
                    except (ValueError, TypeError, OverflowError):
                        pass
            elif status == 408 or status >= 500:
                kind = "transient"
            elif status in {401, 402, 403}:
                kind = "config"
        elif isinstance(exc, httpx.TransportError):
            kind = "transient"
        elif isinstance(exc, OXRConfigError):
            kind = "config"
        return PageResult(
            page_num=page_num,
            status="failed",
            error=str(exc),
            error_kind=kind,
            retry_after=retry_after,
            requested_at=requested,
            elapsed_ms=int(1000 * (monotonic() - start)),
        )

    def parse_page(self, pdf_path: Path, page_num: int) -> PageResult:
        start, requested = monotonic(), datetime.now(UTC)
        try:
            target, headers, extensions = self._target()
            response = self.client.post(
                target,
                headers=headers,
                extensions=extensions,
                **self._request_data(pdf_path, page_num),
            )
            return self._decoded(response, page_num, requested, start)
        except Exception as exc:
            return self._failed(exc, page_num, requested, start)

    async def parse_async(self, pdf_path: Path, page_num: int) -> PageResult:
        import anyio

        try:
            import httpx
        except ImportError as exc:
            raise EngineUnavailable("请安装 remote 依赖组以使用 OXR") from exc

        start, requested = monotonic(), datetime.now(UTC)
        try:
            target, headers, extensions = await anyio.to_thread.run_sync(
                self._target, abandon_on_cancel=True
            )
            fields = await anyio.to_thread.run_sync(
                self._request_data, pdf_path, page_num, abandon_on_cancel=True
            )
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(90, connect=10), trust_env=False
            ) as client:
                response = await client.post(
                    target, headers=headers, extensions=extensions, **fields
                )
            return self._decoded(response, page_num, requested, start)
        except Exception as exc:
            return self._failed(exc, page_num, requested, start)
