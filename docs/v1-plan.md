# ReadWeb v1 实施计划（极简端到端内核）

所属纲领：[docs/design.md](design.md) ｜ 技术与视觉规范：[docs/tech-spec.md](tech-spec.md)
阶段定位：`v1` 最小核心验证版——**先用 30 分钟微实验确认行内公式管线，再以插件化接口一气呵成跑通“短篇 PDF → 纯净连续网页 → 浏览器插件无损伴读”全链路**。
状态：待执行

---

## 1. v1 策略与边界

### 1.1 核心工程决策：30 分钟行内公式排雷 + 单引擎直通主线

1. **前置排雷（Task 0）**：由于 `Docling` 默认模块化管线的 `do_formula_enrichment` 仅处理独立公式块而易漏转句内数学符号，v1 开工第一步先拿 `14-attention-is-all-you-need.pdf` 第 3–4 页实测对比 **`Docling VLM`（`Granite-Docling-258M-MLX`）** 与 **标准管线** 的行内公式 LaTeX 还原效果及单页耗时，用实测结果拍板默认管线参数（若行内公式仍不达标，立即切换备选宽松协议引擎 `Marker`）。
2. **职责纯净的 `PdfParserPlugin` 协议**：解析插件只负责“输入 PDF 与页码，返回语义块与左上角归一化坐标”，不碰文件存储路径、原页渲染或图片裁剪。以后平级新增任何新解析插件均不影响存储与渲染层。

### 1.2 v1 范围与延后项

- **v1 必做闭环**：指定 PDF 样本 → 按页解析并落盘多引擎隔离的 `Slice` 缓存 → 执行基础跨页断段合并 → 渲染符合插件契约的连续流式 HTML（含本地 KaTeX + `copy-tex` + 原页图弹层对照） → `pytest` 契约单测 + 本地轻量 Web 预览验收。
- **延后至 v2**：Web 书架拖拽上传首页、阅读进度记忆、独立 Worker 进程池、`P0/P1/P2` 抢占队列与 `SSE + IntersectionObserver` 滚动实时解锁。
- **延后至 v3**：EPUB / URL / Markdown / DOCX 多格式适配器、千页教材专属精修（边栏注记抽离、定理习题专属样式）、全文搜索与静态站点打包导出。

---

## 2. 核心接口与数据结构规格

### 2.1 纯解析插件协议（`src/readweb/adapters/pdf/plugin_base.py`）

插件职责严格与磁盘存储解耦；且强制在插件出口统一将 `bbox` 转换为**左上角原点 `(0, 0)`、归一化 `[0.0, 1.0]` 相对坐标**（消除 Docling 左下角原点与 `pypdfium2` 左上角原点不一致导致的裁图错位）：

```python
class ParserCapabilities(BaseModel):
    inline_math: bool = True
    display_math: bool = True
    tables: bool = True

class ParsedPage(BaseModel):
    page_num: int                     # 1-based PDF 页码
    blocks: list[Block]               # 已过滤页眉页脚后的语义块序列（含归一化左上角 bbox）

class PdfParserPlugin(Protocol):
    name: str                         # 插件唯一标识，如 "docling-vlm" 或 "docling-std"
    version: str                      # 插件及底层库版本指纹，用于缓存隔离
    capabilities: ParserCapabilities

    def load(self) -> None:
        """预加载模型并常驻内存"""

    def close(self) -> None:
        """释放模型资源"""

    def parse_pages(
        self, pdf_path: Path, page_numbers: list[int]
    ) -> list[ParsedPage]:
        """仅解析指定页码（1-based），返回纯内存结构化结果，不读写业务缓存目录"""
```

上层 `PdfAdapter` 统一负责：调用 `pypdfium2` 提取元数据/目录与原页 WebP 底图、调用当前激活的 `PdfParserPlugin` 获取 `ParsedPage`、按 `FIGURE`（或降级公式/表格）的归一化 `bbox` 从原页高清裁剪 WebP 插图、打上跨页续接标记并写入 `Store`。

### 2.2 内容分片与结构化行内模型（`src/readweb/core/models.py`）

弃用易与原生 MathML `<math>` 标签撞名且有转义风险的字符串占位写法，改用类型安全的**结构化行内片段 `InlineRun`**：

```python
class SliceKind(str, Enum):
    PAGE = "page"           # PDF 等固定页格式
    CHAPTER = "chapter"     # v3 EPUB 等分章重排格式
    SECTION = "section"     # v3 网页 / Markdown 等单篇或分节格式

class TextRun(BaseModel):
    type: Literal["text"] = "text"
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    href: str | None = None

class MathRun(BaseModel):
    type: Literal["math"] = "math"
    latex: str

InlineRun = Annotated[TextRun | MathRun, Field(discriminator="type")]

class BlockType(str, Enum):
    HEADING = "heading"         # 标题 (level: 1..4)
    PARAGRAPH = "paragraph"     # 正文段落 (runs)
    EQUATION = "equation"       # 独立公式块 (latex + 可选编号 tag + 可选兜底裁图)
    CODE = "code"               # 代码/伪代码块 (code_text + language)
    FIGURE = "figure"           # 插图 (image_path + caption_runs)
    TABLE = "table"             # 表格 (table_html 或降级 image_path + caption_runs)
    LIST = "list"               # 列表 (ordered + items)
    FOOTNOTE = "footnote"       # 页脚注释

class Block(BaseModel):
    id: str                                         # 如 "s0003-b04"
    type: BlockType
    level: int | None = None                        # HEADING 层级 (1..4)
    runs: list[InlineRun] = []                      # HEADING / PARAGRAPH / FOOTNOTE 行内序列
    latex: str | None = None                        # EQUATION LaTeX 源码
    equation_tag: str | None = None                 # EQUATION 右侧编号，如 "(1)"
    code_text: str | None = None                    # CODE 原始缩进文本
    code_lang: str | None = None                    # CODE 语言标识
    ordered: bool = False                           # LIST 是否为有序列表
    items: list[list[InlineRun]] = []               # LIST 列表项集合
    table_html: str | None = None                   # TABLE 净化后的标准 <table> HTML
    image_path: str | None = None                   # FIGURE 或兜底公式/表格的相对裁图路径
    caption: list[InlineRun] = []                   # 图表题注（支持含行内公式的题注并参与翻译）
    bbox: tuple[float, float, float, float] | None = None  # 左上角原点归一化坐标 [x0, y0, x1, y1] ∈ [0, 1]
    continues_from_prev: bool = False               # 与上一分片末尾段落跨页断句续接
    continues_to_next: bool = False                 # 向下一分片开头段落跨页断句延续

class Slice(BaseModel):
    schema_version: str = "1.0"
    slice_id: str                                   # 如 "p0003"
    kind: SliceKind = SliceKind.PAGE
    index: int                                      # 1-based 序号（PDF 页码）
    parser_id: str                                  # 如 "docling-vlm"
    parser_version: str                             # 如 "docling-2.147.0"
    aspect_ratio: float = 0.7727                    # 原页 width / height，供未解锁态等比预留高度
    page_image: str | None = None                   # 原页对照底图相对路径 ("assets/pages/p0003.webp")
    blocks: list[Block]
```

### 2.3 内容寻址与多引擎隔离存储（`local/store/`）

文档目录以 `<可读短名>-<文件内容 sha256 前 8 位>` 命名；解析分片与引擎相关的裁剪图按 `parser_id` 分目录存放，确保切换解析器或升级参数时新旧结果可并存对比：

```text
local/store/14-attention-is-all-you-need-8f3c2a19/
  meta.json                              # 标题、总页数、文件 sha256、书签目录 (TOC)、默认激活 parser_id
  assets/
    pages/p0001.webp                     # 与解析器无关：pypdfium2 导出的原页清晰对照底图
    crops/docling-vlm/p0003-b02.webp     # 按具体解析器 bbox 裁剪出的高清插图
  slices/
    docling-vlm/
      s0001.json                         # 单分片 Slice 缓存（带 schema_version 与 parser_version）
      s0002.json
```

### 2.4 跨页段落缝合与 HTML 渲染契约（`src/readweb/renderer/`）

- **跨页断段合并（Cross-Slice Stitching）**：
  - 渲染连续已解锁的 `Slice` 序列时，若前一页末尾 `PARAGRAPH` 标记 `continues_to_next=True`（无句末终结标点 `. ? !`）且后一页首个正文块标记 `continues_from_prev=True`（以小写字母、连接符号或行内公式起始），渲染器将其 `runs` 合并进**同一个 `<p>` 标签**（自动还原英文连字符断词如 `atten-\ntion` -> `attention`）。
  - 翻页位置仅插入一个侧边零干扰页码锚点 `<span class="page-marker notranslate" id="page-4" translate="no" data-page="4">p.4</span>`（`user-select: none`），使沉浸式翻译始终拿到完整连贯的自然段。
- **运行入口（`src/readweb/app/`）**：
  - `uv run readweb parse local/14-attention-is-all-you-need.pdf [--pages 1-5] [--parser ...]`：增量解析并写入分片缓存。
  - `uv run readweb serve`：启动本地 `FastAPI` 阅读服务（`http://127.0.0.1:8000`），提供文档列表与 `/read/<doc_id>` 流式网页阅读。

---

## 3. 交付任务清单与量化验收标准（Tasks）

- [ ] **Task 0：行内公式与单页耗时 30 分钟微验证（排雷步）**
  - 初始化最小 `uv` Python 3.12 环境，拿 `14-attention-is-all-you-need.pdf` 第 3–4 页（含双栏、架构图、Attention 矩阵独立公式及大量 $d_{\text{model}}, \sqrt{d_k}$ 行内公式）实测 `Docling VLM (Granite-Docling-MLX)` 与 `Docling 标准管线`（必要时加测 `Marker`），记录至 `tmp/parser-spike.md`：
    1. 热态单页解析耗时（目标：本机 M5 Pro 上单页 `< 5s`）；
    2. 行内公式是否准确输出为独立可识别的 LaTeX 而非退化纯文本；
    3. 图框 `bbox` 是否准确覆盖 Figure 1 / Figure 2。
  - 据此敲定 `v1` 首发默认插件实现。
- [ ] **Task 1：工程骨架、数据模型与内容寻址分片仓库**
  - 完善 `pyproject.toml`（集成 `ruff`、`pyright`、`pytest`），建立 `src/readweb/{core,adapters,renderer,app}` 与 `tests/`。
  - 实现 `Slice` / `Block` / `InlineRun` 模型、`local/store/<doc_id>/` 读写管理，以及 `PdfParserPlugin` 纯协议接口。
- [ ] **Task 2：首发解析插件、`pypdfium2` 图像链路与跨页续接判定**
  - 实现 `pypdfium2` 文档探针（页数、宽高比、TOC 提取，无书签时平滑退化）、原页 WebP 渲染与基于左上角归一化 `bbox` 的高清插图裁剪。
  - 实现首发解析插件（含页眉页脚过滤、坐标归一化转换）及相邻页断句 `continues_to_next / continues_from_prev` 判定。
- [ ] **Task 3：连续流式 HTML 渲染器、本地 Web 服务与 `pytest` 契约测试**
  - 打包本地离线 `KaTeX v0.19.1`（含 `copy-tex`），实现纸感双语排版 CSS、跨页合段渲染、`<dialog>` 原页对照脚本及 `FastAPI` 阅读路由。
  - 编写 `pytest` 自动化测试套件：校验公式/代码/页码微标 `translate="no" + notranslate` 100% 覆盖、无原生标签冲突、归一化坐标越界检查、跨页连字符与断句合并单测，以及典型样张 HTML 快照测试。
- [ ] **Task 4：`local/` 三篇论文全量跑通与量化验收**
  - 全量跑通 `14-attention-is-all-you-need.pdf`、`20-coffee-automaton.pdf`、`23-scaling-laws-neural-language-models.pdf`。
  - **验收指标**：
    1. **插件伴读实测**：Chrome 开启**沉浸式翻译**双语模式，双栏论文呈单列连续流式排版，跨页段落不断句，行内与独立公式无误译或吞字。
    2. **公式保真与复制**：KaTeX 渲染零脚本报错；随机抽查 20 处行内/独立公式与原页核对一致；框选含公式句子按 `Cmd+C` 可粘贴还原 `$...$` LaTeX。
    3. **结构与性能记录**：各篇一级/二级章节标题层级与原文一致；记录每篇平均单页热态解析耗时与缓存命中渲染耗时（缓存直出 `< 100ms`）。
