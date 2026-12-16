from pathlib import Path
from typing import Protocol

from readweb.core.models import EngineInfo as EngineInfo
from readweb.core.models import PageResult as PageResult
from readweb.core.models import RawBlock as RawBlock


class EngineUnavailable(Exception):
    pass


class PdfParserPlugin(Protocol):
    info: EngineInfo

    def load(self) -> None:
        """预加载模型或初始化 API 客户端"""
        ...

    def close(self) -> None:
        """释放资源"""
        ...

    def parse_page(self, pdf_path: Path, page_num: int) -> PageResult:
        """解析单页；不读写业务缓存目录。单页失败时返回 status="failed"，不抛异常；超时由插件内部负责"""
        ...

    def parse_pages(self, pdf_path: Path, page_nums: list[int]) -> list[PageResult]:
        """可选批量扩展口；基类 BasePdfParser 提供默认实现（逐页调用 parse_page），v1 插件无需覆盖"""
        ...


class BasePdfParser:
    info: EngineInfo

    def load(self) -> None:
        pass

    def close(self) -> None:
        pass

    def parse_page(self, pdf_path: Path, page_num: int) -> PageResult:
        raise NotImplementedError

    def parse_pages(self, pdf_path: Path, page_nums: list[int]) -> list[PageResult]:
        return [self.parse_page(pdf_path, num) for num in page_nums]


class RemotePdfParser(PdfParserPlugin, Protocol):
    """Optional capabilities for remote providers. Local plugins stay synchronous."""

    async def parse_async(self, pdf_path: Path, page_num: int) -> PageResult: ...

    def test_connection(self) -> tuple[bool, str]: ...
