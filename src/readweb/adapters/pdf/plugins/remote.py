"""Shared single-page transport. Never include response bodies or headers in errors."""

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from io import BytesIO
from pathlib import Path
from time import monotonic

import anyio
import httpx
from PIL import Image, ImageDraw

from ..http_guard import RequestTarget, UrlResolver, resolve_public_url
from ..plugin_base import BasePdfParser, PageResult


class ProbeEndpointError(ValueError):
    """A rejected target must remain HTTP 422 at the workbench boundary."""


class RemoteError(Exception):
    def __init__(self, message, kind="fatal"):
        super().__init__(message)
        self.kind = kind


def _retry_after(value: str) -> float | None:
    value = value.strip()
    if value.isdecimal() and len(value) <= 10:
        return float(value)
    try:
        return max(
            0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        )
    except (ValueError, TypeError, OverflowError):
        return None


def classify_probe_error(exc: Exception) -> tuple[str, str]:
    """Map probe exceptions to structured reason codes and reader-friendly Chinese messages."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in {401, 403}:
            return "auth_invalid", "密钥无效或没有权限，请核对后重新填写"
        if code == 402:
            return "insufficient_balance", "账户余额不足，请充值后再试"
        if code == 429:
            return "rate_limited", "请求过于频繁，请稍后再试"
        if code in {408, 502, 503, 504}:
            return "network_error", "服务暂时不可用或响应超时，请稍后再试"
        return "invalid_response", "服务返回异常结果，请检查服务地址或密钥后重试"
    if isinstance(exc, (httpx.TransportError, OSError)):
        return "network_error", "网络连接失败或超时，请检查网络和服务地址"
    if isinstance(exc, ProbeEndpointError):
        return "invalid_endpoint", "服务地址无效，请检查后重试"
    if isinstance(exc, RemoteError):
        detail = str(exc).lower()
        if "missing" in detail and "key" in detail:
            return "auth_invalid", "请先填写并保存 API 密钥"
        if exc.kind == "config":
            return "auth_invalid", "密钥无效、权限不足或配额已用尽，请检查服务设置"
        return "invalid_response", "服务返回的数据格式无法识别，请检查服务地址"
    return "invalid_response", "服务返回的数据格式无法识别，请检查服务地址"


def failure(exc: Exception) -> dict:
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        kind = "fatal"
        delay = None
        if code == 429:
            kind = "rate_limited"
            delay = _retry_after(exc.response.headers.get("Retry-After", ""))
        elif code in {401, 402, 403}:
            kind = "config"
        elif code == 408 or code >= 500:
            kind = "transient"
        return dict(error=f"HTTP {code}", error_kind=kind, retry_after=delay)
    if isinstance(exc, httpx.TransportError):
        return dict(error="OCR transport error", error_kind="transient")
    if isinstance(exc, RemoteError):
        return dict(error=str(exc), error_kind=exc.kind)
    return dict(error="Invalid OCR input or response", error_kind="fatal")


def png_bytes(page: Image.Image) -> bytes:
    with BytesIO() as buffer:
        page.save(buffer, "PNG")
        return buffer.getvalue()


class RemoteParser(BasePdfParser):
    timeout = httpx.Timeout(90, connect=10)
    endpoint: str

    def __init__(
        self, base_url: str, api_key: str | None, resolve_target: UrlResolver | None
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.resolve_target = resolve_target
        self.client: httpx.Client | None = None

    def load(self):
        if self.client is None:
            self.client = httpx.Client(
                timeout=self.timeout, trust_env=False, follow_redirects=False
            )

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None

    def _target(self) -> RequestTarget:
        url = self.base_url + self.endpoint
        if self.resolve_target:
            return self.resolve_target(url)
        return resolve_public_url(url, private=False)

    def _fields(self, png: bytes) -> dict:
        raise NotImplementedError

    def _page(self, path: Path, number: int) -> bytes:
        raise NotImplementedError

    def _decode(self, data: dict) -> dict:
        raise NotImplementedError

    def _probe(self, data: dict) -> bool:
        self._decode(data)
        return True

    def _request(self, path: Path | None = None, number: int = 1):
        try:
            target, headers, extensions = self._target()
        except (OSError, ValueError) as exc:
            if path is None:
                if isinstance(exc, OSError):
                    raise
                raise ProbeEndpointError("Invalid OCR endpoint") from exc
            raise RemoteError("OCR endpoint could not be validated", "config") from exc
        if path is None:
            with Image.new("RGB", (128, 80), "white") as sample:
                ImageDraw.Draw(sample).text((12, 30), "ReadWeb", fill="black")
                png = png_bytes(sample)
        else:
            png = self._page(path, number)
        fields = self._fields(png)
        return dict(
            url=target,
            headers={**headers, **fields.pop("headers", {})},
            extensions=extensions,
            **fields,
        )

    def probe_connection(self) -> tuple[bool, str, str]:
        try:
            request = self._request()
            with httpx.Client(
                timeout=httpx.Timeout(25, connect=10),
                trust_env=False,
                follow_redirects=False,
            ) as client:
                response = client.post(**request)
            ok = self._probe(response.raise_for_status().json())
        except (ProbeEndpointError, OSError):
            # Preserve the API's distinction between rejected targets and DNS failures.
            raise
        except (httpx.HTTPError, RemoteError, ValueError, TypeError, KeyError) as exc:
            reason, message = classify_probe_error(exc)
            return False, reason, message
        if ok:
            return True, "ok", "连接成功"
        return False, "invalid_response", "服务未能解析测试图片，请检查服务地址或稍后再试"

    def test_connection(self) -> tuple[bool, str]:
        ok, _reason, message = self.probe_connection()
        return ok, message

    def _result(self, response, number, requested, start):
        return PageResult(
            page_num=number,
            requested_at=requested,
            elapsed_ms=int(1000 * (monotonic() - start)),
            **response,
        )

    def parse_page(self, pdf_path: Path, page_num: int) -> PageResult:
        start, requested = monotonic(), datetime.now(UTC)
        try:
            self.load()
            assert self.client is not None
            response = self.client.post(**self._request(pdf_path, page_num))
            data = dict(status="ok", **self._decode(response.raise_for_status().json()))
        except Exception as exc:
            data = dict(status="failed", **failure(exc))
        return self._result(data, page_num, requested, start)

    async def parse_async(self, pdf_path: Path, page_num: int) -> PageResult:
        start, requested = monotonic(), datetime.now(UTC)
        try:
            request = await anyio.to_thread.run_sync(
                self._request, pdf_path, page_num, abandon_on_cancel=True
            )
            async with httpx.AsyncClient(
                timeout=self.timeout, trust_env=False, follow_redirects=False
            ) as client:
                response = await client.post(**request)
            data = dict(status="ok", **self._decode(response.raise_for_status().json()))
        except Exception as exc:
            data = dict(status="failed", **failure(exc))
        return self._result(data, page_num, requested, start)
