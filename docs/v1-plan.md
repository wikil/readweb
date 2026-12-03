# ReadWeb v1 实施计划（极简端到端内核 + 关键风险排雷）

所属纲领：[docs/design.md](design.md) ｜ 技术与视觉规范：[docs/tech-spec.md](tech-spec.md)
阶段定位：`v1` 最小核心验证版——**先用两个限时 spike 排掉最大的两个风险（解析引擎选型、渐进插入与浏览器插件的配合），再跑通 “PDF → RawBlock → 核心归一化与完整性校验 → Slice 缓存 → 章节连续网页 → 插件无损伴读” 全链路**。
状态：待执行（v1.4 修订：随 design.md v1.3 同步——章节冻结与页中切分、章节级 `dc.identifier`、尾段扣留释放条件、raw / slices 分层缓存、文本层全书预统计、召回 + 精确率校验、引擎输出清洗、测试夹具与仓库红线；v1.3：纳入 OXR API 作为远程评估候选与可选远程插件）

---

## 1. v1 策略与边界

### 1.1 核心工程决策

1. **两个前置 spike（Task 0a / 0b），各限时 1 天**：引擎选型的结论决定默认插件，**也决定 v2 调度器需要多复杂**；插件配合 spike 的结论决定 DOM 契约能否落地。spike 结论沉淀到 `docs/spikes/`（只放结论与指标，不放受版权保护的大段正文），原始输出放 `tmp/`。
2. **插件只识别，归一化归核心**：`PdfParserPlugin` 只返回带标签的 `RawBlock`；页眉页脚过滤、标题校正、兜底裁图、续接信号、完整性校验统一由 `pipeline/normalize` 实现，保证换引擎时结果可比。
3. **跨页缝合在渲染时判定**：缓存只存单页信号，渲染器结合相邻两页结果决定是否合段，并执行尾段扣留规则。
4. **完整性兜底从 v1 起就生效**：无法结构化的区域降级为裁图，逐页做文本层召回 + 精确率校验，绝不静默丢内容。
5. **阅读单元是章节**：v1 已提供章节路由；章节划分导入即冻结；未解析的页静态显示原页图占位（v1 不做实时推送）。
6. **原始结果与归一化结果分层缓存**：插件输出的 `PageResult` 原样存入 `raw/`，`slices/` 由它派生。归一化规则改动只需重算，不必重跑引擎；契约测试直接使用录制的 `PageResult` 夹具，CI 不安装 Docling、不访问远程 API。

### 1.2 v1 范围与延后项

- **v1 必做闭环**：CLI 按页或按章解析 → 归一化与完整性校验 → 多引擎隔离的 Slice 缓存 → 渲染时缝合的章节 HTML（本地 KaTeX + `copy-tex` + 零文本页码 + 原页 `<dialog>` 对照） → `pytest` 契约测试 → 本地 Web 预览验收。
- **延后至 v2**：阅读游标调度与按引擎并发、SSE 推送与视口滚动锚定、PDF 内链跳转、阅读进度、单页换引擎的 UI、书架与拖拽导入、引擎设置界面、跨平台打包。
- **延后至 v3**：EPUB / URL / Markdown / DOCX 适配器、按 `role` 精修教材排版、脚注重排、全文搜索、纠错覆盖层、个人离线归档导出。

---

## 2. 核心接口与数据结构规格

### 2.1 解析插件协议（`src/readweb/adapters/pdf/plugin_base.py`）

插件只负责识别：输入 PDF 与页码，输出带标签的原始块。**坐标统一转换为左上角原点 `(0, 0)`、归一化到 `[0.0, 1.0]`**（消除 Docling 左下角原点与 `pypdfium2` 左上角原点不一致导致的裁图错位）。

```python
BBox = tuple[float, float, float, float]          # 左上角原点归一化 [x0, y0, x1, y1] ∈ [0, 1]

class EngineInfo(BaseModel):
    name: str                          # 插件唯一标识，如 "docling-vlm" / "docling-std" / "oxr-api"
    version: str                       # 插件及底层库精确版本（记录在 raw / slice 内，不进入命名空间）
    compat_version: str                # 输出兼容版本（如底层库主版本）；补丁升级不使缓存失效
    config_hash: str                   # 管线参数指纹（模型 ID 与模型 revision、选项、endpoint）；与 name、compat_version 共同组成缓存命名空间
    remote: bool = False               # 是否会把文档内容发送给第三方服务（UI/CLI 必须明示）
    privacy_notice: str | None = None  # 远程服务的额外隐私/数据使用提示（如 OXR Free API 数据可能用于模型改进）
    max_concurrency: int = 1           # 本地加速器引擎为 1；远程 API 按限流设置
    supports_ocr: bool = False         # 能否处理没有文本层的扫描页

class RawLabel(str, Enum):
    TEXT = "text"; TITLE = "title"; SECTION_HEADER = "section_header"
    FORMULA = "formula"; CODE = "code"; PICTURE = "picture"; TABLE = "table"
    LIST_ITEM = "list_item"; CAPTION = "caption"; FOOTNOTE = "footnote"
    REFERENCE = "reference"         # 参考文献条目（避免整页参考文献落入 UNKNOWN 被降级为裁图）
    DOCUMENT_INDEX = "document_index"  # 书内目录 / 索引页
    PAGE_HEADER = "page_header"; PAGE_FOOTER = "page_footer"; UNKNOWN = "unknown"

class RawBlock(BaseModel):
    label: RawLabel
    runs: list[InlineRun] = []      # 文本类块的行内序列（含行内公式）
    latex: str | None = None        # FORMULA
    code_text: str | None = None    # CODE
    table_html: str | None = None   # TABLE（不可信，由核心层清洗）
    level_hint: int | None = None   # 标题层级提示（由核心层用 TOC 校正）
    list_level: int | None = None   # LIST_ITEM 嵌套层级（0 为顶层），用于构造 ListItem.children
    bbox: BBox
    confidence: float | None = None # 多数引擎不提供块级置信度，默认 None

class PageResult(BaseModel):
    page_num: int                   # 1-based
    status: Literal["ok", "failed"]
    blocks: list[RawBlock] = []
    error: str | None = None        # 失败原因（超时、限流、输出异常等）
    elapsed_ms: int
    requested_at: datetime          # 请求时间（远程服务可能静默更换模型，便于回溯）
    provenance: dict[str, str] = {} # 引擎返回的模型 / 服务版本等元信息（有则记录）

class PdfParserPlugin(Protocol):
    info: EngineInfo

    def load(self) -> None:
        """预加载模型或初始化 API 客户端"""

    def close(self) -> None:
        """释放资源"""

    def parse_page(self, pdf_path: Path, page_num: int) -> PageResult:
        """解析单页；不读写业务缓存目录。单页失败时返回 status="failed"，不抛异常；超时由插件内部负责"""

    def parse_pages(self, pdf_path: Path, page_nums: list[int]) -> list[PageResult]:
        """可选批量扩展口；基类 BasePdfParser 提供默认实现（逐页调用 parse_page），v1 插件无需覆盖"""
```

- 接口按单页设计：抢占粒度本来就是一页，失败也按页隔离。远程插件可以在内部复用 `adapters/pdf` 提供的“拆出单页 PDF”或单页渲染图片工具；本地插件可在内部缓存整份文档的句柄。`parse_pages` 只为日后接入异步批处理型服务（如 MinerU 在线 API）预留，调度器在 v1 只调用单页接口。
- **标签映射表**：每个插件在实现中维护一张显式的“引擎原生标签 → `RawLabel`”映射表（Docling、OXR 各一张，Task 0a 时整理），映射不到的才落入 `UNKNOWN`，并在 spike 报告中列出。
- 上层 `PdfAdapter` 负责：`pypdfium2` 快速探针（页数、尺寸、印刷页码、TOC）、后台文本层索引（见 §2.3）、按需渲染原页 WebP、按 bbox 裁图；`pipeline` 负责把 `PageResult` 原样写入 `raw/`，再交给归一化层并写入 `slices/`。

### 2.2 Block IR 与 Slice（`src/readweb/core/models.py`）

行内与块级都使用**可辨识联合**（discriminated union），保证类型安全，也让 pyright 的严格检查真正起作用：

```python
class TextRun(BaseModel):
    type: Literal["text"] = "text"
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    script: Literal["sup", "sub"] | None = None   # 非数学的上下标
    href: str | None = None                       # 外链，或 "#..." 形式的内链

class MathRun(BaseModel):
    type: Literal["math"] = "math"
    latex: str

class RefRun(BaseModel):                          # v1 可空；有 PDF 链接注释或引擎能识别时填充
    type: Literal["ref"] = "ref"
    kind: Literal["footnote", "citation", "xref"]
    text: str                                     # 原文显示，如 "[12]" "(3)" "²"
    target: str | None = None                     # 目标锚点

InlineRun = Annotated[TextRun | MathRun | RefRun, Field(discriminator="type")]

class BlockBase(BaseModel):
    id: str                          # "p0003-b04"（页码 + 页内序号；换引擎后会变，阅读进度等持久状态不得依赖它；稳定锚点留到 v3 纠错层再设计）
    page: int                        # 出处页码（1-based）
    bbox: BBox | None = None
    role: str | None = None          # 预留语义角色：abstract / theorem / proof / definition / exercise / algorithm / references ...（v3 渲染）
    confidence: float | None = None

class HeadingBlock(BlockBase):   type: Literal["heading"];   level: int; runs: list[InlineRun]
class ParagraphBlock(BlockBase): type: Literal["paragraph"]; runs: list[InlineRun]
class EquationBlock(BlockBase):  type: Literal["equation"];  latex: str; tag: str | None = None; crop: str | None = None
class CodeBlock(BlockBase):      type: Literal["code"];      code_text: str; lang: str | None = None; crop: str | None = None
class FigureBlock(BlockBase):    type: Literal["figure"];    crop: str; caption: list[InlineRun] = []
class TableBlock(BlockBase):     type: Literal["table"];     table_html: str | None = None; crop: str | None = None; caption: list[InlineRun] = []
class ListItem(BaseModel):       runs: list[InlineRun]; children: list["ListItem"] = []
class ListBlock(BlockBase):      type: Literal["list"];      ordered: bool = False; items: list[ListItem]
class FootnoteBlock(BlockBase):  type: Literal["footnote"];  marker: str | None = None; runs: list[InlineRun]
class FallbackBlock(BlockBase):  type: Literal["fallback"];  crop: str; reason: str   # 无法结构化的区域，以原页裁图展示，绝不丢弃

Block = Annotated[HeadingBlock | ParagraphBlock | EquationBlock | CodeBlock | FigureBlock
                  | TableBlock | ListBlock | FootnoteBlock | FallbackBlock, Field(discriminator="type")]

class PageSignals(BaseModel):
    ends_open: bool                  # 跳过末尾浮动体与脚注后，最后一个正文块是段落且未闭合；若该块是独立公式 / 列表 / 代码 / 表格则恒为 False
    starts_continuation: bool        # 跳过开头浮动体后，第一个正文块是段落且疑似续接上一页；否则恒为 False
    text_recall: float | None        # 文本层词 / n-gram 被解析输出覆盖的比例（防漏）；文本层缺失或不可信时为 None
    text_precision: float | None     # 解析输出词 / n-gram 能在文本层找到的比例（防编造、重复循环）；同上

class DroppedRegion(BaseModel):
    label: RawLabel                  # 如 page_header / page_footer
    text: str
    bbox: BBox

class Slice(BaseModel):              # 解析单元缓存（PDF 下为单页），由 raw/ 中的 PageResult 派生
    schema_version: str = "2"
    normalizer_version: str          # 归一化规则版本；与当前代码不一致时从 raw/ 重算，不重跑引擎
    kind: Literal["page", "chapter"] = "page"
    index: int                       # 1-based 页码
    engine: str
    engine_version: str              # 引擎精确版本（来自 EngineInfo.version）
    config_hash: str
    status: Literal["ok", "failed"]
    blocks: list[Block] = []
    dropped: list[DroppedRegion] = []  # 归一化时过滤掉的内容（留档备查）
    signals: PageSignals | None = None
```

文档级元数据（与解析引擎无关）：

```python
class PageInfo(BaseModel):
    index: int                       # 1-based
    width_pt: float
    height_pt: float                 # 宽高比由尺寸计算，不设默认值
    label: str | None = None         # 印刷页码（/PageLabels），如 "xii" "41"
    text_layer: Literal["none", "ok", "unreliable"] | None = None  # 后台检测；None 表示尚未检测完成

class TocEntry(BaseModel):
    title: str; level: int; page: int; children: list["TocEntry"] = []

class Chapter(BaseModel):            # 阅读单元（导入时推导，写入后冻结）
    slug: str                        # 如 "ch03-insights-and-algorithms" / "frontmatter" / "p0001-0020" / "full"
    kind: Literal["full", "frontmatter", "chapter", "pages"]
    title: str
    start_page: int
    end_page: int
    start_heading: str | None = None # 本章在 start_page 页中起始时用于定位切分点的 TOC 标题；整页起始时为 None

class DocumentMeta(BaseModel):       # meta.json：与解析引擎无关，导入后不再变更
    doc_id: str                      # 源文件 sha256 前 12 位（与文件名无关）
    sha256: str
    title: str
    source_file: str = "source.pdf"
    page_count: int
    pages: list[PageInfo]
    toc: list[TocEntry]
    chapters: list[Chapter]          # 导入即冻结，见下方推导规则
    chaptering: str                  # 推导策略与版本，如 "toc-l1@1"；策略升级不回溯改写已导入文档

class DocumentState(BaseModel):      # state.json：随用户操作变化的可变状态，与 meta.json 分离
    active_engine: str               # 当前激活的引擎命名空间
    # v2：page_overrides（单页换引擎的来源记录）、阅读进度（页码 + 页内偏移）
```

**章节推导规则**（Task 2 实现，结果写入 `meta.json` 后冻结）：

1. 页数 `≤ SHORT_DOC_PAGES`（初始 40，可配置、可校准）→ 单个 `full` 章，TOC 只作页内目录。
2. 有 TOC 的长书 → 按 TOC 顶级条目划分；单章超过 `MAX_CHAPTER_PAGES`（初始 120）时下钻一级；首个条目之前的页面归入 `frontmatter`。
3. 无 TOC → 按固定页数（初始 20）分组为 `pages` 章；解析中发现的标题只补全侧边导航，不重新分组。
4. 章节可能在页中起始（TOC 只给出起始页）时，记录 `start_heading`，并让上一章的 `end_page` 等于该页（共享页）。共享页只解析一次、两章共同引用；渲染时在匹配到的章标题块处切分，标题块之前归上一章、标题块及其后归新章；共享页未解析时两章都显示其占位；匹配不到标题块时整页归属新章、上一章不渲染该页内容，保证不重复、不遗漏。

### 2.3 核心归一化层（`src/readweb/pipeline/normalize.py`）

**前置：全书文本层索引（`TextLayerIndex`，`adapters/pdf/textlayer.py`）**——导入后由后台基于 `pypdfium2` 文本层一次性计算并落盘为 `textlayer.json`，与解析进度无关：

- 逐页文本层可信度（`none` / `ok` / `unreliable`）：私用区字符、无法映射字形、不可打印字符占比过高（Type3 字体、缺失 ToUnicode 等）判为 `unreliable`；
- 跨页重复行：按“规范化文本（数字替换为占位符）+ 纵向位置带”统计出现频次，得出疑似页眉页脚模式；
- 断词词表：全书中以连字符形式出现过的复合词（如 `self-attention`），供跨页与行内断词判断。

对每个 `PageResult` 依次执行：

1. **RawBlock → Block 映射**：给块分配 `id` 和 `page`；`PICTURE` / 降级的 `TABLE` 按 bbox 裁图。`REFERENCE` 聚合为 `role="references"` 的 `ListBlock`，`DOCUMENT_INDEX` 聚合为 `role="toc"` 的 `ListBlock`；`LIST_ITEM` 按 `list_level` 构造嵌套。`CAPTION` 只做简单规则：紧邻（上或下）的图 / 表即绑定为其 `caption`，孤立的退化为 `role="caption"` 的段落，不做重型几何配对。
2. **页眉页脚过滤**：剔除 `PAGE_HEADER` / `PAGE_FOOTER`，并用 `TextLayerIndex` 的重复行模式补充判断；无文本层或文本层不可信的页只按引擎标签过滤。被剔除的内容写入 `dropped`。
3. **兜底降级**：`UNKNOWN` 块、置信度低于阈值的块（仅当引擎提供置信度）、结构异常的块（例如检测到重复循环输出）→ 生成 `FallbackBlock` 裁图。
4. **标题校正**：用 TOC 标题做模糊匹配，校正 `HeadingBlock.level`；匹配不上的标题保留 `level_hint`。
5. **续接信号**：按 §2.2 `PageSignals` 的严格定义计算 `ends_open` / `starts_continuation`——只有段落参与；跳过浮动体与脚注，但**不跳过**独立公式、列表、代码与表格。v1 只缝合段落，列表、代码、表格、独立公式跨页一律不缝合。
6. **完整性校验**：将解析出的正文与 `pypdfium2` 文本层逐页做**词 / n-gram 多重集合**比对（不依赖阅读顺序；先统一 Unicode 连字、断词连字符与空白；排除公式与 `dropped` 区域），得到 `text_recall` 与 `text_precision`。任一低于阈值（初始召回 0.97、精确 0.95，Task 0a 后校准）的页面在 CLI 与页面上标记；文本层为 `none` / `unreliable` 的页面不计算、单独列出。
7. **输出清洗**：`table_html` 经 `nh3` 白名单清洗（只保留表格结构标签与 `colspan` / `rowspan`）；`TextRun.href` 只允许 `http` / `https` / `mailto` / `#` 锚点，其余置空；所有文本与 LaTeX 在模板层统一转义。

### 2.4 内容寻址与多引擎隔离存储

```text
<store_root>/                              # 开发期默认 local/store/，可配置
  8f3c2a19d4e1/                            # doc_id = sha256 前 12 位
    source.pdf                             # 导入时复制，保证后续按需解析始终可回读
    meta.json                              # DocumentMeta（导入后冻结）
    state.json                             # DocumentState（active_engine 等可变状态）
    textlayer.json                         # TextLayerIndex（后台一次性计算）
    pages/p0003.webp                       # 与引擎无关的原页图（按需渲染后缓存）
    engines/
      docling-vlm@2-1a2b3c4d/              # <engine>@<compat_version>-<config_hash 前 8 位>
        raw/p0003.json                     # 插件原始 PageResult（含 requested_at、provenance）
        slices/p0003.json                  # 由 raw 派生的归一化 Slice（带 normalizer_version）
        crops/p0003-b02.webp
```

- 所有 JSON 和图片都**原子写入**（先写临时文件，再 `rename`）。
- `raw/` 是昂贵产物，`slices/` 与 `crops/` 是可重建的派生物：`normalizer_version` 与当前代码不一致时，从 `raw/` 重算即可。
- 命名空间只含输出兼容版本，补丁升级不使缓存失效；对 VLM 引擎，模型 ID 与 revision 必须进入 `config_hash`。远程服务可能静默换模型，靠 `raw/` 中的 `requested_at` 与 `provenance` 回溯。
- 切换 `active_engine` 后，某页如果在新引擎下没有缓存，v1 显示占位图并提示可以解析，**不混用**其他引擎的结果；v2 的单页换引擎会把来源显式记录在页级覆盖配置里。

### 2.5 章节渲染与跨页缝合（`src/readweb/renderer/`）

- **章节组装**：按 `Chapter` 的页范围读取 `active_engine` 的 Slice，拼成 Block 流；首尾共享页按 `start_heading` 规则切分（见 §2.2 章节推导规则第 4 条）。
- **跨页缝合（渲染时判定）**：当第 N 页 `ends_open=True` 且第 N+1 页 `starts_continuation=True` 时，把第 N 页最后一个正文段与第 N+1 页第一个正文段的 `runs` 合并进**同一个 `<p>`**；夹在两者之间的浮动体（图、表）与脚注后移到合并段之后。只有段落参与缝合（信号定义已保证）。
  - **断词连字符**：页末以 `-` 结尾且续段以小写字母开头时，默认去掉连字符直接拼接；如果带连字符的形式在 `TextLayerIndex` 断词词表中出现过（例如 `self-attention`），则保留连字符；无文本层的扫描件保守保留连字符。
- **尾段扣留**：如果第 N 页 `ends_open=True`，而第 N+1 页尚未解析，第 N 页的未闭合尾段不以正文输出，在第 N+1 页的占位区以该段 bbox 的原页裁图示意；第 N+1 页开头的续接段同理，要等第 N 页就绪后才输出。连续扣留不设上限。（v1 为静态渲染，但规则与 v2 动态解锁保持一致。）
  - **释放条件**（满足任一即把尾段按现状输出为独立段落）：第 N+1 页 `status="failed"`；第 N+1 页无文本层且当前引擎 `supports_ocr=False`；第 N+1 页不属于本章；第 N+1 页已解析但 `starts_continuation=False`（含首个正文块为独立公式、列表、表格等）。
- **零文本页码锚点**：在页面分界处插入 `<a class="page-marker notranslate" translate="no" id="page-4" href="#page-4" data-page="4" data-label="41" aria-label="第 4 页（印刷页 41）"></a>`，显示文字由 CSS `::before { content: attr(data-label) }` 生成；即使落在合并段中间，也不会污染文本。点击打开 `<dialog>` 原页对照，并高亮对应 bbox。
- **公式**：KaTeX（`trust: false`、`throwOnError: false`）在首屏同步渲染；动态插入的片段先在 `<template>` 内渲染完再插入（v1 通过 spike 0b 验证，并与服务端原生 MathML 方案对照）。`FallbackBlock` 与可疑块（低置信或召回 / 精确率异常页上的块）带 `data-confidence` / `data-flag`，并配轻量视觉提示。
- **文档身份（章节级）**：每个章节页 `<head>` 声明 `<meta name="dc.identifier" content="urn:x-readweb:sha256:<sha256>/<chapter_slug>">` 与 `<meta name="dc.relation.ispartof" content="urn:x-readweb:sha256:<sha256>">`，避免各章被批注插件视为同一文档（canonical 的写法以 spike 0b 的实测结论为准）。
- **运行入口（`src/readweb/app/`）**：
  - `uv run readweb parse local/14-attention-is-all-you-need.pdf [--pages 1-5 | --chapter 3] [--engine docling-vlm|oxr-api]`：导入（复制源文件）并增量解析，结束时输出每页召回 / 精确率、文本层不可信页与失败页清单；首次使用远程引擎时打印 `privacy_notice`。
  - `uv run readweb serve`：启动本地 FastAPI 服务（`http://127.0.0.1:8000`）。`/` 为文档列表，`/read/<doc_id>` 为目录页，`/read/<doc_id>/<chapter_slug>` 为章节阅读页。

---

## 3. 交付任务清单与量化验收标准（Tasks）

- [ ] **Task 0a：解析引擎选型 spike（限时 1 天）**
  - 候选：本地引擎 `Docling VLM（Granite-Docling，Apple Silicon 走 MLX）`、`Docling 标准管线（开启 formula enrichment）`；远程 API 首选候选 **`OXR Free API`**（`https://free-oxr.somark.ai/api/v1` / `.cn` 镜像，纯 HTTP 调用、免 Key，兼容自托管 OXR 与商业 SoMark API），视需要可再补其他远程 API 候选（如 MinerU 在线 API、Mistral OCR）。`Marker` 为 GPL-3.0 协议，最多作为隔离子进程做效果参照，不进入主依赖。
  - 样本：`14-attention-is-all-you-need.pdf` 第 3–4 页（双栏、架构图、大量行内公式，公开 arXiv 论文，本地与远程候选全量对比）；`The-Nature-Of-Computation.pdf` 4 页（正文、定理与证明、伪代码、习题各一页，spike 时选定；**注意**：OXR Free API 官方说明其免费接口数据可能用于模型改进，受版权保护样本默认仅跑本地引擎，不自动上传 Free API）。
  - 指标：
    1. **正文保真**：与文本层对比的召回率、精确率与错字率，以及有无漏段、编造、重复循环（同时用于校准 §2.3 的两个阈值）；
    2. **公式**：行内与独立公式能否输出为可识别的 LaTeX（Attention 样本对照 arXiv LaTeX 源码）；
    3. **结构**：双栏阅读顺序、标题层级、图框 bbox 是否准确覆盖 Figure 1 / Figure 2；整理各引擎原生标签集与 `RawLabel` 映射表，记录是否提供块级置信度；
    4. **吞吐与成本**：热态单页耗时、冷启动时间、内存峰值；远程引擎记录端到端延迟、排队波动、可用并发与稳定性（Free API 无生产 SLA，不可作为唯一默认引擎）；
    5. **结论**：确定默认本地插件、评估 `oxr-api` 实测定位，并判断 v2 调度能否简化为“单 worker + 游标预读”。
  - 产出：`docs/spikes/parser-selection.md`。
- [ ] **Task 0b：渐进插入 × 浏览器插件 spike（限时 1 天）**
  - 写一个静态页加一段极简脚本，按延迟分批插入预先准备好的片段，在 Chrome 中开启沉浸式翻译、Chrome 自带翻译与 Hypothesis，验证：
    1. 新插入的段落能被翻译插件自动感知并翻译；
    2. 片段在 `<template>` 内渲染好公式再插入时，译文中的公式完好；对比“插入后再渲染”，确认是否存在竞态；
    3. 尾段扣留后合并插入的完整段落，被当作一个整句翻译；
    4. 零文本页码锚点不出现在译文、复制结果与 `textContent` 中；
    5. Hypothesis 批注在换端口后能否凭章节级 `dc.identifier` / canonical 重新关联；两个章节页（同一 `dc.relation.ispartof`）之间的批注互不串扰；
    6. `translate="no"` / `notranslate` 在两种翻译插件下均被遵守；
    7. **公式输出对照**：KaTeX（HTML + MathML 双层）与服务端原生 MathML 两组，分别检查段落 `textContent` 是否出现重复公式文本、翻译插件与 Hypothesis 锚点是否受影响、复制还原 LaTeX 是否可行及排版质量；结论决定是否切换公式渲染路线。
  - 产出：`docs/spikes/progressive-plugin.md`。若结论与 DOM 契约冲突，先修订 design.md 再进入 Task 3。
- [ ] **Task 1：工程骨架、数据模型与存储**
  - 完善 `pyproject.toml`（`ruff`、`pyright`、`pytest`；本地与远程引擎分可选依赖组），建立 `src/readweb/{core,adapters,pipeline,renderer,app}` 与 `tests/`。
  - 实现 §2.2 模型、§2.4 Store（导入时复制源文件、内容哈希 ID、引擎命名空间、`raw/` 与 `slices/` 分层、`meta.json` 与 `state.json` 分离、原子写入）与 `PdfParserPlugin` 协议（含 `BasePdfParser` 默认 `parse_pages`）。
  - 测试夹具：`tests/fixtures/` 只放自行合成的小样例（合成 PDF 与录制 / 手写的 `PageResult` JSON），提供从 `raw` 夹具回放的 `FakePlugin`；`.gitignore` 已为 `tests/fixtures/**/*.pdf` 放行。受版权保护样本（含 arXiv 论文与 TNoC）的产物与快照一律只放 `local/`。
  - 单测：模型序列化往返；同一文件改名后 `doc_id` 不变；并发写入不产生残缺文件；`normalizer_version` 变化时从 `raw/` 重建 `slices/`。
- [ ] **Task 2：PDF 适配器、首发插件与核心归一化层**
  - `pypdfium2` 探针只读页数、尺寸、印刷页码与 TOC（千页书 `< 2s`）；文本层检测与 `TextLayerIndex`（可信度、重复行、断词词表）放后台计算；按需渲染原页图、bbox 裁图；按 §2.2 章节推导规则生成并冻结章节。
  - 实现 Task 0a 选定的默认本地插件（只做识别与坐标归一化，含标签映射表），以及 §2.3 的全部归一化步骤、完整性校验与输出清洗。
  - 实现轻量的 **`oxr-api` 可选远程插件**（基于 `httpx`，可配置 `base_url` / `api_key`，一套实现兼容 OXR Free API、自托管 OXR 与商业 SoMark API；声明 `remote=True`、`supports_ocr=True` 及 Free API `privacy_notice`；请求开启 `feature_config={"keep_header_footer": true}` 交核心层统一过滤，按 `page_size` 归一化像素 `bbox`，并将块内 `$...$` 切分为 `TextRun`/`MathRun`、`Title` 置 `level_hint=None` 交 TOC 校正），借此在 v1 同步验证远程插件协议与多引擎隔离存储。
    - `$...$` 切分器必须单独测试：货币金额（`$5`、`$3.2 million`）、转义的 `\$`、`$$...$$` 独立公式、未配对的 `$`；无法可靠配对时整段按纯文本输出，宁可少识别公式也不把正文吞进公式。
- [ ] **Task 3：章节渲染器、本地 Web 服务与契约测试**
  - 打包离线 KaTeX（含 `copy-tex`），实现纸感双语排版 CSS、章节组装、渲染时缝合、尾段扣留、零文本页码、`<dialog>` 原页对照（高亮 bbox）、低置信提示，以及 FastAPI 路由。
  - `pytest`：
    - **DOM 契约检查器**：公式、代码、页码锚点的 `translate="no"` 与 `notranslate` 覆盖率 100%；页码锚点无文本节点；`<article>` 内不出现 `iframe` 和绝对定位；LaTeX 与文本已正确转义；章节页声明章节级 `dc.identifier` 与 `dc.relation.ispartof`；
    - **清洗用例**：`table_html` 中的 `<script>`、事件属性、`javascript:` 链接被移除；`TextRun.href` 非法协议被置空；
    - **缝合用例**：普通续接、上页以独立公式结尾（不缝合）、下页以独立公式开头（不缝合并立即释放尾段）、中间夹浮动体、末尾是脚注、断词连字符与复合词（查文本层词表）、下一页未解析时的尾段扣留、连续多页扣留；
    - **扣留释放用例**：下一页 `failed`、下一页为扫描件且引擎不支持 OCR、章节末页、下一页 `starts_continuation=False`；
    - **章节用例**：短文档整篇一章、`frontmatter`、页中起章的共享页切分（匹配到 / 匹配不到标题块）、无 TOC 固定分组；
    - **归一化与召回 / 精确率单测**（含双栏乱序文本层、重复循环输出、文本层不可信页）；
    - **HTML 快照**：基于 `tests/fixtures/` 合成样例的快照入库；真实样本的快照只存 `local/`，供日后换引擎时本地回归对比。
- [ ] **Task 4：样本全量跑通与量化验收**
  - 样本：三篇 arXiv 论文全文，加上 `The-Nature-Of-Computation.pdf` 的一个完整章节（20–40 页，含定理、伪代码、习题）。arXiv 的 LaTeX 源码作为评测基准，由用户放入 `local/`。
  - **验收指标**（初始阈值，Task 0a 后校准）：
    1. **插件伴读**：沉浸式翻译双语模式与 Chrome 自带翻译下，双栏论文呈单列连续排版；跨页段落不断句；公式没有被误译或吞字；页码不混入译文。
    2. **公式保真**：KaTeX 渲染零脚本报错；arXiv 样本每篇人工对齐 30–50 处公式与 LaTeX 源码，建成固定金标（存 `local/`，不做全自动宏展开与全文配对），用规范化后的 token 编辑距离自动比较并报告一致率，此后作为回归基线；TNoC 章节随机人工抽查 20 处，与原页核对；`Cmd+C` 复制含公式的句子能还原出 `$...$`。
    3. **完整性**：每页文本召回率不低于 0.97、精确率不低于 0.95（Task 0a 后校准），否则被标记；文本层不可信页单独列出并人工抽查；无法结构化的区域 100% 以 `FallbackBlock` 呈现，零静默丢失。
    4. **结构**：标题层级与 TOC（或论文自身的章节编号）一致率不低于 95%。
    5. **性能记录**：平均热态单页解析耗时；缓存命中时服务端渲染单章耗时 `< 100ms`；浏览器端 KaTeX 渲染完成时间；TTFR 估算（以首个完整正文段落计，通常需 2–3 页解析完成，为 v2 提供基线）。
