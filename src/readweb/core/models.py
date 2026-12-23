"""The source-independent reading model and frozen document metadata."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field


def ordered_box(
    box: tuple[float, float, float, float],
) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise ValueError("bbox must enclose a region on the visible page")
    return box


BBox = Annotated[tuple[float, float, float, float], AfterValidator(ordered_box)]


class RawLabel(StrEnum):
    TEXT = "text"
    TITLE = "title"
    SECTION_HEADER = "section_header"
    FORMULA = "formula"
    CODE = "code"
    PICTURE = "picture"
    TABLE = "table"
    LIST_ITEM = "list_item"
    CAPTION = "caption"
    FOOTNOTE = "footnote"
    REFERENCE = "reference"  # 参考文献条目（避免整页参考文献落入 UNKNOWN 被降级为裁图）
    DOCUMENT_INDEX = "document_index"  # 书内目录 / 索引页
    PAGE_HEADER = "page_header"
    PAGE_FOOTER = "page_footer"
    UNKNOWN = "unknown"


class PdfLinkTarget(BaseModel):
    page: int = Field(ge=1)
    y: float | None = Field(default=None, ge=0, le=1)


class TextRun(BaseModel):
    type: Literal["text"] = "text"
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    script: Literal["sup", "sub"] | None = None
    href: str | None = None
    pdf_target: PdfLinkTarget | None = None


class MathRun(BaseModel):
    type: Literal["math"] = "math"
    latex: str
    href: str | None = None
    pdf_target: PdfLinkTarget | None = None


class RefRun(BaseModel):
    type: Literal["ref"] = "ref"
    kind: Literal["footnote", "citation", "xref"]
    text: str
    target: str | None = None
    pdf_target: PdfLinkTarget | None = None


InlineRun = Annotated[TextRun | MathRun | RefRun, Field(discriminator="type")]


class BlockBase(BaseModel):
    id: str
    page: int
    bbox: BBox | None = None
    role: str | None = None
    confidence: float | None = None


class HeadingBlock(BlockBase):
    type: Literal["heading"]
    level: int
    runs: list[InlineRun]


class ParagraphBlock(BlockBase):
    type: Literal["paragraph"]
    runs: list[InlineRun]


class EquationBlock(BlockBase):
    type: Literal["equation"]
    latex: str
    tag: str | None = None
    crop: str | None = None


class CodeBlock(BlockBase):
    type: Literal["code"]
    code_text: str
    lang: str | None = None
    crop: str | None = None


class FigureBlock(BlockBase):
    type: Literal["figure"]
    crop: str
    caption: list[InlineRun] = []


class TableBlock(BlockBase):
    type: Literal["table"]
    table_html: str | None = None
    crop: str | None = None
    caption: list[InlineRun] = []


class ListItem(BaseModel):
    runs: list[InlineRun]
    bbox: BBox | None = None
    children: list["ListItem"] = []


class ListBlock(BlockBase):
    type: Literal["list"]
    ordered: bool = False
    items: list[ListItem]


class FootnoteBlock(BlockBase):
    type: Literal["footnote"]
    marker: str | None = None
    runs: list[InlineRun]


class FallbackBlock(BlockBase):
    type: Literal["fallback"]
    crop: str
    reason: str
    crop_kind: Literal["text", "graphic"] = "text"


Block = Annotated[
    HeadingBlock
    | ParagraphBlock
    | EquationBlock
    | CodeBlock
    | FigureBlock
    | TableBlock
    | ListBlock
    | FootnoteBlock
    | FallbackBlock,
    Field(discriminator="type"),
]


class PageSignals(BaseModel):
    ends_open: bool
    starts_continuation: bool
    text_recall: float | None
    text_precision: float | None
    suspect_dropped: bool = False
    missing_words: int | None = None
    max_missing_run: int | None = None


class DroppedRegion(BaseModel):
    label: RawLabel
    text: str
    bbox: BBox


type PageError = Literal["transient", "rate_limited", "config", "fatal"]
NONTERMINAL_ERRORS = frozenset({"transient", "rate_limited", "config"})


class Slice(BaseModel):
    schema_version: str = "2"
    normalizer_version: str
    kind: Literal["page", "chapter"] = "page"
    index: int
    engine: str
    engine_version: str
    config_hash: str
    status: Literal["ok", "failed"]
    error_kind: PageError | None = None
    blocks: list[Block] = []
    dropped: list[DroppedRegion] = []
    signals: PageSignals | None = None


class PageInfo(BaseModel):
    index: int
    width_pt: float
    height_pt: float
    label: str | None = None


class TocEntry(BaseModel):
    title: str
    level: int
    page: int
    children: list["TocEntry"] = []


class Chapter(BaseModel):
    slug: str
    kind: Literal["full", "frontmatter", "chapter", "pages"]
    title: str
    start_page: int
    end_page: int
    start_heading: str | None = None


class DocumentMeta(BaseModel):
    doc_id: str
    sha256: str
    title: str
    source_file: str = "source.pdf"
    page_count: int
    pages: list[PageInfo]
    toc: list[TocEntry]
    chapters: list[Chapter]
    chaptering: str
    chapter_languages: dict[str, str] = {}


class ReadingProgress(BaseModel):
    chapter_slug: str
    page: int = Field(ge=1)
    page_offset: float = Field(default=0, ge=0, le=1)
    updated_at: datetime


class DocumentState(BaseModel):
    active_engine: str = ""
    page_overrides: dict[int, str] = {}
    render_gen: int = Field(default=1, ge=1)
    progress: ReadingProgress | None = None
    last_opened_at: datetime | None = None

    def namespace_for(self, page: int, default: str = "") -> str:
        return self.page_overrides.get(page) or self.active_engine or default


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
    error_kind: PageError | None = None
    retry_after: float | None = None
    elapsed_ms: int
    requested_at: datetime  # 请求时间（远程服务可能静默更换模型，便于回溯）
    provenance: dict[str, str] = {}  # 引擎返回的模型 / 服务版本等元信息（有则记录）
