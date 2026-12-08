"""The source-independent reading model and frozen document metadata."""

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


class TextRun(BaseModel):
    type: Literal["text"] = "text"
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    script: Literal["sup", "sub"] | None = None
    href: str | None = None


class MathRun(BaseModel):
    type: Literal["math"] = "math"
    latex: str


class RefRun(BaseModel):
    type: Literal["ref"] = "ref"
    kind: Literal["footnote", "citation", "xref"]
    text: str
    target: str | None = None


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


class DroppedRegion(BaseModel):
    label: RawLabel
    text: str
    bbox: BBox


class Slice(BaseModel):
    schema_version: str = "2"
    normalizer_version: str
    kind: Literal["page", "chapter"] = "page"
    index: int
    engine: str
    engine_version: str
    config_hash: str
    status: Literal["ok", "failed"]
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


class DocumentState(BaseModel):
    active_engine: str
