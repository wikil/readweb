from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel

from readweb.core.models import BBox, InlineRun, RawLabel


class EngineInfo(BaseModel):
    name: str  # 插件唯一标识，如 "docling-vlm" / "docling-std" / "oxr-api"
    version: str  # 插件及底层库精确版本（记录在 raw / slice 内，不进入命名空间）
    compat_version: str  # 输出兼容版本（如底层库主版本）；补丁升级不使缓存失效
    config_hash: str  # 管线参数指纹（模型 ID 与模型 revision、选项、endpoint）；与 name、compat_version 共同组成缓存命名空间

    @property
    def namespace(self) -> str:
        return f"{self.name}@{self.compat_version}-{self.config_hash[:8]}"

    remote: bool = False  # 是否会把文档内容发送给第三方服务（UI/CLI 必须明示）
    privacy_notice: str | None = (
        None  # 远程服务的额外隐私/数据使用提示（如 OXR Free API 数据可能用于模型改进）
    )
    max_concurrency: int = 1  # 本地加速器引擎为 1；远程 API 按限流设置
    supports_ocr: bool = False  # 能否处理没有文本层的扫描页


class RawBlock(BaseModel):
    label: RawLabel
    runs: list[InlineRun] = []  # 文本类块的行内序列（含行内公式）
    latex: str | None = None  # FORMULA
    code_text: str | None = None  # CODE
    table_html: str | None = None  # TABLE（不可信，由核心层清洗）
    level_hint: int | None = None  # 标题层级提示（由核心层用 TOC 校正）
    list_level: int | None = (
        None  # LIST_ITEM 嵌套层级（0 为顶层），用于构造 ListItem.children
    )
    bbox: BBox
    confidence: float | None = None  # 多数引擎不提供块级置信度，默认 None


class PageResult(BaseModel):
    page_num: int  # 1-based
    status: Literal["ok", "failed"]
    blocks: list[RawBlock] = []
    error: str | None = None  # 失败原因（超时、限流、输出异常等）
    elapsed_ms: int
    requested_at: datetime  # 请求时间（远程服务可能静默更换模型，便于回溯）
    provenance: dict[str, str] = {}  # 引擎返回的模型 / 服务版本等元信息（有则记录）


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
