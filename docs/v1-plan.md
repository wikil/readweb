# ReadWeb v1 实施计划（极简端到端内核 + 关键风险排雷）

> **状态**：实施中（核心 API 路径已落地并作为 v2 基线；Task 0b / 1 / 3 已完成，Task 0a / 2 / 4 未结项——本地 Docling 模型部署已延后至 v3，四篇论文公式自动评分门槛与 128 项人工签收未通过，详见 [v1 验收记录](spikes/v1-acceptance.md)）。

所属纲领：[docs/design.md](design.md) ｜ 技术与视觉规范：[docs/tech-spec.md](tech-spec.md)
阶段定位：`v1` 最小核心验证版——**先用两个限时 spike 排掉最大的两个风险（解析引擎选型、渐进插入与浏览器插件的配合），再跑通 “PDF → RawBlock → 核心归一化与完整性校验 → Slice 缓存 → 章节连续网页 → 插件无损伴读” 全链路**。
修订历史：v1.5 修正双栏验收样本并区分异常检测能力与可读质量门槛、让 0a/0b spike 结论真正决定后续实现、`textlayer.json` 作为文本层状态唯一真相源并明确与 Slice/TTFR 时序、补齐首尾段对称释放契约并统一表格为浮动体、bbox 参照最终可见原页图并加旋转/CropBox 回归测试；v1.4 随 design.md v1.3 同步；v1.3 纳入 OXR API 候选。

---

## 1. v1 策略与边界

### 1.1 核心工程决策

1. **两个前置 spike（Task 0a / 0b），各限时 1 天，结论直接拍板后续交付**：引擎选型（0a）决定默认本地插件、实测远程端点范围、冻结 Task 4 质量门槛，**也决定 v2 调度器复杂度**；插件配合（0b）决定 DOM 契约落地与公式渲染路线（KaTeX 或服务端原生 MathML）。spike 结论沉淀到 `docs/spikes/`（只放结论与指标，不放受版权保护的大段正文），原始输出放 `tmp/`。
2. **插件只识别，归一化归核心**：`PdfParserPlugin` 只返回带标签的 `RawBlock`；页眉页脚过滤、标题校正、兜底裁图、续接信号、完整性校验统一由 `pipeline/normalize` 实现，保证换引擎时结果可比。
3. **跨页缝合在渲染时判定**：缓存只存单页信号，渲染器结合相邻两页结果决定是否合段，并执行**首尾对称**的跨页边界扣留与释放规则。
4. **完整性兜底从 v1 起就生效**：引擎返回但无法结构化的区域降级为 `FallbackBlock` 裁图；引擎彻底漏识别的段落通过逐页文本层召回 + 精确率校验（含误删 `dropped` 防盲区）提示查看整页原图，绝不静默丢内容。
5. **阅读单元是章节**：v1 已提供章节路由；章节划分导入即冻结；未解析的页静态显示原页图占位（v1 不做实时推送）。
6. **原始结果与归一化结果分层缓存**：插件输出的 `PageResult` 原样存入 `raw/`，`slices/` 由它派生。归一化规则改动只需重算，不必重跑引擎；契约测试直接使用录制的 `PageResult` 夹具，CI 不安装 Docling、不访问远程 API。

### 1.2 v1 范围与延后项

- **v1 必做闭环**：CLI 按页或按章解析 → 归一化与完整性校验 → 多引擎隔离的 Slice 缓存 → 渲染时缝合的章节 HTML（落地 Task 0b 胜出公式渲染方案 + 零文本页码 + 原页 `<dialog>` 对照） → `pytest` 契约测试 → 本地 Web 预览与端到端量化验收。
- **延后至 v2**：阅读游标调度与按引擎并发、SSE 推送与视口滚动锚定、PDF 内链跳转、阅读进度、单页换引擎的 UI、书架与拖拽导入、引擎设置界面、跨平台打包。
- **延后至 v3**：EPUB / URL / Markdown / DOCX 适配器、按 `role` 精修教材排版、脚注重排、全文搜索、纠错覆盖层、个人离线归档导出。

---

## 2. 核心接口与数据结构规格

### 2.1 解析插件协议（`src/readweb/adapters/pdf/plugin_base.py`）

插件只负责识别：输入 PDF 与页码，输出带标签的原始块。**坐标参照物明确为“读者看到的那张最终可见原页图”**——即应用 `/Rotate` 与 `/CropBox` 后渲染出的 `pages/pNNNN.webp` 位图，以位图左上角为 `(0, 0)`、按可见页图宽高归一化到 `[0.0, 1.0]`（`pypdfium2` 的 PDF 页面坐标默认也是左下角原点，须通过其坐标转换接口映射到渲染位图坐标，避免在带旋转或非零 `CropBox` 的页面上裁错公式或高亮偏移）。

```python
BBox = tuple[float, float, float, float]          # 相对最终可见原页图左上角归一化 [x0, y0, x1, y1] ∈ [0, 1]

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
    ends_open: bool                  # 跳过末尾浮动体（图、表）与脚注后，最后一个正文块是段落且未闭合；若该块是独立公式 / 列表 / 代码则恒为 False
    starts_continuation: bool        # 跳过开头浮动体（图、表）与脚注后，第一个正文块是段落且疑似续接上一页；若该块是独立公式 / 列表 / 代码则恒为 False
    text_recall: float | None        # 文本层词 / n-gram 被解析输出覆盖的比例（防漏）；文本层缺失或不可信时为 None
    text_precision: float | None     # 解析输出词 / n-gram 能在文本层找到的比例（防编造、重复循环）；同上
    suspect_dropped: bool = False    # 是否存在未命中跨页重复模式且疑似误删正文的 dropped 区域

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
    width_pt: float                  # 应用 /Rotate 与 /CropBox 后的可见页宽（pt），用于计算真实宽高比
    height_pt: float                 # 应用 /Rotate 与 /CropBox 后的可见页高（pt），不设默认值
    label: str | None = None         # 印刷页码（/PageLabels），如 "xii" "41"
    # 注：逐页文本层状态（none / ok / unreliable）不在 meta.json 中记录，统一以 textlayer.json 为唯一真相源，确保 meta.json 导入即冻结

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

**前置：全书文本层索引（`TextLayerIndex`，`adapters/pdf/textlayer.py`）**——基于 `pypdfium2` 文本层一次性计算并落盘为 `textlayer.json`，作为逐页文本层状态与全书统计的**唯一真相源**（不回写已冻结的 `meta.json`）：

- 逐页文本层可信度（`none` / `ok` / `unreliable`）：私用区字符、无法映射字形、不可打印字符占比过高（Type3 字体、缺失 ToUnicode 等）判为 `unreliable`；
- 跨页重复行：按“规范化文本（数字替换为占位符）+ 纵向位置带”统计出现频次，得出疑似页眉页脚模式；
- 断词词表：全书中以连字符形式出现过的复合词（如 `self-attention`），供跨页与行内断词判断。
- **与首个可读段落（TTFR）的时序契约**：
  - 正式写入 `slices/` 的归一化结果**必须**依赖已就绪的 `textlayer.json`，绝不把未经全书索引校准的中间态写入正式 `Slice`（避免与单向 DOM 契约冲突）；
  - v1（CLI `readweb parse`）在首次归一化落盘前同步确保 `textlayer.json` 构建完成（每文档只算一次）；
  - Task 0a 与 Task 4 在本地 1004 页教材上直接实测 `textlayer.json` 构造耗时，验证其是否阻塞首段 TTFR：若耗时极低（如 `< 2s`），v2 保持“等待索引就绪再落盘正式 Slice”；若耗时显著，v2 再拆分单页即时校验与全书统计边界。

对每个 `PageResult` 依次执行：

1. **RawBlock → Block 映射**：给块分配 `id` 和 `page`；`PICTURE` / 降级的 `TABLE` 按可见原页图归一化 bbox 裁图。`REFERENCE` 聚合为 `role="references"` 的 `ListBlock`，`DOCUMENT_INDEX` 聚合为 `role="toc"` 的 `ListBlock`；`LIST_ITEM` 按 `list_level` 构造嵌套。`CAPTION` 只做简单规则：紧邻（上或下）的图 / 表即绑定为其 `caption`，孤立的退化为 `role="caption"` 的段落，不做重型几何配对。
2. **页眉页脚过滤**：剔除 `PAGE_HEADER` / `PAGE_FOOTER`，并用 `TextLayerIndex` 的重复行模式补充判断；无文本层或文本层不可信的页只按引擎标签过滤。被剔除的内容写入 `dropped`。
3. **兜底降级**：`UNKNOWN` 块、置信度低于阈值的块（仅当引擎提供置信度）、结构异常的块（例如检测到重复循环输出）→ 生成 `FallbackBlock` 裁图。
4. **标题校正**：用 TOC 标题做模糊匹配，校正 `HeadingBlock.level`；匹配不上的标题保留 `level_hint`。
5. **续接信号**：按 §2.2 `PageSignals` 的严格定义计算 `ends_open` / `starts_continuation`——只有段落参与；跳过浮动体（图、表）与脚注，**不跳过**独立公式、列表与代码。v1 只缝合段落，列表、代码、独立公式跨页一律不缝合，夹在中间的图、表与脚注由渲染器后移。
6. **完整性校验（含防误删盲区）**：将解析出的正文与 `pypdfium2` 文本层逐页做**词 / n-gram 多重集合**比对（不依赖阅读顺序；先统一 Unicode 连字、断词连字符与空白；排除公式），得到 `text_recall` 与 `text_precision`。
   - **堵住 `dropped` 盲区**：只有**命中 `TextLayerIndex` 跨页重复模式**（或位于窄页边带且短于页眉页脚词数上限）的 `dropped` 区域才允许从召回率分母中排除；若引擎将未命中重复模式的较长文本标为页眉/页脚，既**不免检**又置 `suspect_dropped=True`，确保正文误删对读者和验收测试均可见。
   - 召回 / 精确率低于阈值（初始召回 0.97、精确 0.95，Task 0a 后校准）或 `suspect_dropped=True` 的页面在 CLI 与网页上标记告警；对于引擎彻底未返回的漏段（无精确 bbox），直接提示读者查看整页原图，不强求合成精确裁图。文本层为 `none` / `unreliable` 的页面不计算分数、单独列出。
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
- **跨页缝合（渲染时判定）**：当第 N 页 `ends_open=True` 且第 N+1 页 `starts_continuation=True` 时，把第 N 页最后一个正文段与第 N+1 页第一个正文段的 `runs` 合并进**同一个 `<p>`**；夹在两者之间的浮动体（图、表）与脚注后移到合并段之后。只有段落参与缝合（`PageSignals` 与此处口径完全一致：图、表、脚注按浮动体跳过并后移；独立公式、列表、代码为硬边界）。
  - **断词连字符**：页末以 `-` 结尾且续段以小写字母开头时，默认去掉连字符直接拼接；如果带连字符的形式在 `TextLayerIndex` 断词词表中出现过（例如 `self-attention`），则保留连字符；无文本层的扫描件保守保留连字符。
- **跨页边界扣留与双向对称释放**：
  - *尾段扣留*：如果第 N 页 `ends_open=True` 且第 N+1 页尚未解析，第 N 页未闭合尾段暂不作为正文输出，在第 N+1 页占位区以该段 bbox 的原页裁图示意；连续扣留不设上限。
  - *首段扣留*：如果第 N+1 页 `starts_continuation=True` 且第 N 页尚未解析（例如从中间页起读或 CLI 按页段解析 `--pages 10-12`），第 N+1 页续接首段同理暂扣在第 N 页占位区以原页裁图示意（并提示前页未解析），待第 N 页就绪或触发释放条件后输出。
  - *双向对称释放条件*（满足任一即立即把暂扣段按现状输出为独立段落）：
    - **尾段释放（看第 N+1 页）**：第 N+1 页 `status="failed"`；第 N+1 页在 `textlayer.json` 中为无文本层且当前引擎 `supports_ocr=False`；第 N+1 页不属于本章；第 N+1 页已解析但 `starts_continuation=False`（含首个正文块为独立公式、列表、代码）。
    - **首段释放（看第 N 页与章边界）**：第 N 页 `status="failed"`；第 N 页在 `textlayer.json` 中为无文本层且当前引擎 `supports_ocr=False`；第 N 页不属于本章；本页为页中起章共享页且该首段位于匹配到的章标题块之后；第 N 页已解析但 `ends_open=False`（含末个正文块为独立公式、列表、代码）。
- **零文本页码锚点**：在页面分界处插入 `<a class="page-marker notranslate" translate="no" id="page-4" href="#page-4" data-page="4" data-label="41" aria-label="第 4 页（印刷页 41）"></a>`，显示文字由 CSS `::before { content: attr(data-label) }` 生成；即使落在合并段中间，也不会污染文本。点击打开 `<dialog>` 原页对照，并高亮对应 bbox。
- **公式**：按 **Task 0b 胜出方案**实现（若胜出为 KaTeX，则离线打包含 `copy-tex`，`trust: false`、`throwOnError: false`，首屏同步渲染、动态片段先在 `<template>` 内定型再插入；若胜出为服务端原生 MathML，则在渲染器直接输出 MathML 并提供同等 LaTeX 复制还原能力）。`FallbackBlock` 与可疑块（低置信、召回 / 精确率异常或 `suspect_dropped` 页上的块）带 `data-confidence` / `data-flag`，并配轻量视觉提示（彻底漏段无 bbox 时提示查看整页原图）。
- **文档身份（章节级）**：每个章节页 `<head>` 声明 `<meta name="dc.identifier" content="urn:x-readweb:sha256:<sha256>/<chapter_slug>">` 与 `<meta name="dc.relation.ispartof" content="urn:x-readweb:sha256:<sha256>">`，避免各章被批注插件视为同一文档（canonical 的写法以 spike 0b 的实测结论为准）。
- **运行入口（`src/readweb/app/`）**：
  - `uv run readweb parse local/14-attention-is-all-you-need.pdf [--pages 1-5 | --chapter 3] [--engine docling-vlm|oxr-api]`：导入（复制源文件）并增量解析，结束时输出每页召回 / 精确率、文本层不可信页与失败页清单；首次使用远程引擎时打印 `privacy_notice`。
  - `uv run readweb serve`：启动本地 FastAPI 服务（`http://127.0.0.1:8000`）。`/` 为文档列表，`/read/<doc_id>` 为目录页，`/read/<doc_id>/<chapter_slug>` 为章节阅读页。

---

## 3. 交付任务清单与量化验收标准（Tasks）

- [ ] **Task 0a：解析引擎选型 spike（限时 1 天）**
  - 候选：本地引擎 `Docling VLM（Granite-Docling，Apple Silicon 走 MLX）`、`Docling 标准管线（开启 formula enrichment）`；远程 API 首选候选 **`OXR Free API`**（`https://free-oxr.somark.ai/api/v1` / `.cn` 镜像，纯 HTTP 调用、免 Key），视需要可再补其他远程 API 候选（如 MinerU 在线 API、Mistral OCR）。`Marker` 为 GPL-3.0 协议，最多作为隔离子进程做效果参照，不进入主依赖。
  - 样本：
    1. `14-attention-is-all-you-need.pdf` 第 3–4 页（**单栏**、第 3 页末句跨页续到第 4 页且中间隔着并排双子图 Figure 2 与图注、大量行内公式——专测跨页缝合、浮动体后移、行内公式与图框 bbox，公开 arXiv 论文，本地与远程全量对比）；
    2. **双栏 arXiv 论文 `2103.14030-swin-transformer.pdf` 第 3–4 页**（ICCV 双栏格式，LaTeX 源码位于 `local/arxiv-src/2103.14030-swin-transformer.tar.gz`；第 3 页为完整左右双栏与密集行内公式，第 4 页顶部有跨双栏架构图 Figure 3、下方为双栏正文与独立公式 `(1)–(3)`——**专测双栏段落阅读顺序与跨栏图表**，弥补无序词袋召回/精确率测不出两栏交错的盲区）；
    3. `The-Nature-Of-Computation.pdf` 4 页（正文、定理与证明、伪代码、习题各一页，spike 时选定；**注意**：OXR Free API 官方说明其免费接口数据可能用于模型改进，受版权保护样本默认仅跑本地引擎，不自动上传 Free API）。
  - 指标：
    1. **正文保真**：与文本层对比的召回率、精确率与错字率，以及有无漏段、正文误判页眉、编造、重复循环；
    2. **公式**：行内与独立公式能否输出为可识别的 LaTeX（arXiv 样本对照 LaTeX 源码）；
    3. **结构与顺序**：在双栏样本上人工核对**段落输出顺序是否左右栏不交错**；在 Attention 第 3–4 页核对跨页句续接与 Figure 2 / 图注 bbox；核对标题层级；整理各引擎原生标签集与 `RawLabel` 映射表，记录是否提供块级置信度；
    4. **吞吐、索引成本与成本**：热态单页耗时、冷启动时间、内存峰值；远程引擎记录端到端延迟、排队波动、可用并发与稳定性（Free API 无生产 SLA，不可作为唯一默认引擎）；**同步实测 `pypdfium2` 扫描 1004 页 `The-Nature-Of-Computation.pdf` 构建 `TextLayerIndex` 的真实耗时**；
    5. **结论与冻结门槛**：确定默认本地插件、明确实测通过的远程端点定位、判断 v2 调度能否简化为“单 worker + 游标预读”，并**校准且冻结 Task 4 的质量通过线**（页面召回/精确率告警线、可直读页占比门槛、金标公式最低一致率）。
  - 产出：`docs/spikes/parser-selection.md`。
- [x] **Task 0b：渐进插入 × 浏览器插件 spike（限时 1 天）**
  - 写一个静态页加一段极简脚本，按延迟分批插入预先准备好的片段，在 Chrome 中开启沉浸式翻译、Chrome 自带翻译与 Hypothesis，验证：
    1. 新插入的段落能被翻译插件自动感知并翻译；
    2. 片段在 `<template>` 内渲染好公式再插入时，译文中的公式完好；对比“插入后再渲染”，确认是否存在竞态；
    3. 边界扣留后合并插入的完整段落，被当作一个整句翻译；
    4. 零文本页码锚点不出现在译文、复制结果与 `textContent` 中；
    5. Hypothesis 批注在换端口后能否凭章节级 `dc.identifier` / canonical 重新关联；两个章节页（同一 `dc.relation.ispartof`）之间的批注互不串扰；
    6. `translate="no"` / `notranslate` 在两种翻译插件下均被遵守；
    7. **公式输出拍板**：KaTeX（HTML + MathML 双层）与服务端原生 MathML 两组，分别检查段落 `textContent` 是否出现重复公式文本、翻译插件与 Hypothesis 锚点是否受影响、复制还原 LaTeX 是否可行及排版质量；**实测胜出方案直接决定 Task 3 的实现**。
  - 产出：`docs/spikes/progressive-plugin.md`。若结论与 DOM 契约冲突，先修订 design.md 再进入 Task 3。
- [x] **Task 1：工程骨架、数据模型与存储**
  - 完善 `pyproject.toml`（`ruff`、`pyright`、`pytest`；本地与远程引擎分可选依赖组），建立 `src/readweb/{core,adapters,pipeline,renderer,app}` 与 `tests/`。
  - 实现 §2.2 模型（`PageInfo` 不含 `text_layer`，`meta.json` 彻底冻结）、§2.4 Store（导入时复制源文件、内容哈希 ID、引擎命名空间、`raw/` 与 `slices/` 分层、`meta.json` / `state.json` / `textlayer.json` 分离、原子写入）与 `PdfParserPlugin` 协议（含 `BasePdfParser` 默认 `parse_pages`）。
  - 测试夹具：`tests/fixtures/` 只放自行合成的小样例（含普通合成 PDF、**旋转 90° 且带非零 `CropBox` 偏移的合成 PDF**、以及录制 / 手写的 `PageResult` JSON），提供从 `raw` 夹具回放的 `FakePlugin`；`.gitignore` 已为 `tests/fixtures/**/*.pdf` 放行。受版权保护样本（含 arXiv 论文与 TNoC）的产物与快照一律只放 `local/`。
  - 单测：模型序列化往返；同一文件改名后 `doc_id` 不变；并发写入不产生残缺文件；`normalizer_version` 变化时从 `raw/` 重建 `slices/`。
- [ ] **Task 2：PDF 适配器、首发插件与核心归一化层**
  - `pypdfium2` 探针只读页数、可见尺寸（应用 `/Rotate` 与 `/CropBox`）、印刷页码与 TOC（千页书 `< 2s`）；`TextLayerIndex`（逐页可信度、重复行、断词词表）落盘 `textlayer.json`（v1 在首次归一化写入 `Slice` 前确保其就绪）；按需渲染原页图、按可见原页图坐标裁图；按 §2.2 章节推导规则生成并冻结章节。
  - 实现 Task 0a 选定的默认本地插件（只做识别与相对最终可见原页图的坐标归一化，含标签映射表），以及 §2.3 的全部归一化步骤、完整性校验（含 `suspect_dropped` 防误删检查）与输出清洗。
  - 实现轻量的远程可选插件（以 Task 0a 实测的 `oxr-api` 端点为首发：基于 `httpx`，预留 `base_url` / `api_key` 配置口，**仅对实际实测过的端点声明兼容**；声明 `remote=True`、`supports_ocr=True` 及 Free API `privacy_notice`；请求开启 `feature_config={"keep_header_footer": true}` 交核心层统一过滤，按最终可见页图尺寸归一化 bbox，并将块内 `$...$` 切分为 `TextRun`/`MathRun`、`Title` 置 `level_hint=None` 交 TOC 校正），借此在 v1 同步验证远程插件协议与多引擎隔离存储。
    - `$...$` 切分器必须单独测试：货币金额（`$5`、`$3.2 million`）、转义的 `\$`、`$$...$$` 独立公式、未配对的 `$`；无法可靠配对时整段按纯文本输出，宁可少识别公式也不把正文吞进公式。
  - 坐标回归单测：使用旋转 90° + 非零 `CropBox` 的合成 PDF，断言裁图与 `<dialog>` 高亮 bbox 均精确命中同一个已知目标区域。
- [x] **Task 3：章节渲染器、本地 Web 服务与契约测试**
  - 落地 **Task 0b 胜出的公式渲染方案**（若为 KaTeX 则离线打包含 `copy-tex`；若为服务端原生 MathML 则直出 MathML 并满足复制还原 LaTeX），实现纸感双语排版 CSS、章节组装、渲染时缝合、首尾对称边界扣留与释放、零文本页码、`<dialog>` 原页对照（高亮 bbox）、低置信 / 低召回 / 疑似误删提示，以及 FastAPI 路由。
  - `pytest`：
    - **DOM 契约检查器**：公式、代码、页码锚点的 `translate="no"` 与 `notranslate` 覆盖率 100%；页码锚点无文本节点；`<article>` 内不出现 `iframe` 和绝对定位；LaTeX 与文本已正确转义；章节页声明章节级 `dc.identifier` 与 `dc.relation.ispartof`；
    - **清洗用例**：`table_html` 中的 `<script>`、事件属性、`javascript:` 链接被移除；`TextRun.href` 非法协议被置空；
    - **缝合用例**：普通续接、上页以独立公式 / 列表 / 代码结尾（不缝合）、下页以独立公式 / 列表 / 代码开头（不缝合并立即释放尾段）、中间夹浮动体（图、表）与末尾脚注（跳过并后移到合并段之后）、断词连字符与复合词（查文本层词表）、相邻页未解析时的尾段 / 首段扣留、连续多页扣留；
    - **双向对称释放用例**：
      - *尾段释放*：下一页 `failed`、下一页为扫描件且引擎不支持 OCR、章节末页、下一页 `starts_continuation=False`；
      - *首段释放*：上一页 `failed`、上一页为扫描件且引擎不支持 OCR、章节首页 / 章首共享页切分点之后、上一页 `ends_open=False`；
    - **异常可见性合成用例**：故意构造“整段漏识别”和“正文误删为页眉”，断言两者均触发可见告警（不会因 `dropped` 剔除而得出满分假象）；
    - **坐标与裁图用例**：旋转 90° + 非零 `CropBox` 合成 PDF 断言裁图与高亮框命中同一已知区域；
    - **章节用例**：短文档整篇一章、`frontmatter`、页中起章的共享页切分（匹配到 / 匹配不到标题块）、无 TOC 固定分组；
    - **归一化与召回 / 精确率单测**（含双栏乱序文本层、重复循环输出、文本层不可信页）；
    - **HTML 快照**：基于 `tests/fixtures/` 合成样例的快照入库；真实样本的快照只存 `local/`，供日后换引擎时本地回归对比。
- [ ] **Task 4：样本全量跑通与量化验收**
  - 样本：三篇单栏 arXiv 论文全文 + **双栏 arXiv 论文 `2103.14030-swin-transformer.pdf` 全文**（14 页），加上 `The-Nature-Of-Computation.pdf` 的一个完整章节（20–40 页，含定理、伪代码、习题）。arXiv 的 LaTeX 源码作为评测基准，存放于 `local/arxiv-src/`。
  - **验收标准**（具体质量通过线由 Task 0a 校准并冻结，**“异常检测能力”与“可读质量门槛”分开验收**）：
    1. **插件伴读与结构还原**：沉浸式翻译双语模式与 Chrome 自带翻译下，**双栏论文呈单列连续且左右栏段落顺序正确（不交错）**；Attention 第 3–4 页跨页句合成同一个 `<p>` 且 Figure 2 与图注各出现一次；公式没有被误译或吞字；页码不混入译文。
    2. **公式保真（报告 + 通过线）**：公式渲染零脚本报错；arXiv 样本每篇人工对齐 30–50 处公式与 LaTeX 源码建成固定金标（存 `local/`），用规范化后的 token 编辑距离自动比对，**单独报告金标公式正确数 / 总数及一致率，并须达到 Task 0a 冻结的最低通过线**；TNoC 章节随机人工抽查 20 处对照原页；`Cmd+C` 复制含公式的句子能还原出 `$...$`。
    3. **异常检测能力 vs 可读质量门槛（两条均须通过）**：
       - *异常检测能力*：合成的“整段漏识别”与“正文误删为页眉” 100% 触发可见告警；引擎返回但无法结构化的区域 100% 降级为 `FallbackBlock`；引擎未返回的漏段通过低召回标记提示查看整页原图。
       - *可读质量门槛*：在全部真实样本上单独报告 **可直接阅读页数 / 需回看原页告警页数 / 文本层不可信页数**；可直接阅读页占比须达到 Task 0a 冻结的通过线（不再以“低分被标记”替代通过条件）；文本层不可信页单独列出并人工抽查。
    4. **标题结构**：标题层级与 TOC（或论文自身的章节编号）一致率不低于 95%。
    5. **性能实测（空缓存端到端）**：
       - 平均热态单页解析耗时；缓存命中时服务端渲染单章耗时 `< 100ms`；浏览器端公式渲染耗时；
       - 直接用本地 1004 页 **`The-Nature-Of-Computation.pdf` 从空缓存端到端实测**：① 目录可见耗时、② 原页图可见耗时、③ `textlayer.json` 构造耗时、④ 首个完整可读段落可见耗时（实测 TTFR，验证全书索引是否挡住读者，为 v2 提供真实基线）。
