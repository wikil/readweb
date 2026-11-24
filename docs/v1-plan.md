# ReadWeb v1 实施计划（极简端到端内核）

所属纲领：[docs/design.md](design.md) ｜ 技术与视觉规范：[docs/tech-spec.md](tech-spec.md)
阶段定位：`v1` 最小核心验证版——**接口先行插件化，首发单解析器快速跑通“短篇 PDF → 纯净语义网页 → 浏览器插件无损伴读”全链路**。
状态：待执行

---

## 1. v1 策略与边界

### 1.1 核心工程决策：接口插件化 + 首发单引擎直通

为了不让前期多模型横向跑分拖累主线交付进度，v1 采取**“架构留好插座，首发只插一个最稳引擎”**的务实策略：
1. **定义干净的 `PdfParserPlugin` 协议**：把第三方解析库完全隔离在单个插件文件内，核心模型、缓存与 HTML 渲染层零外部解析器耦合。
2. **v1 直接选定 `Docling` 作为首发默认插件**：
   - **选型理由**：MIT 开源协议，Apple Silicon（`arm64` MPS）原生支持顺滑（`uv add docling` 一键安装）；Python SDK 原生支持实例常驻内存与 `page_range=(start, end)` 按页区间解析（天然契合后续渐进式解锁）；自带结构化文档树（标题层级、双栏阅读顺序、`do_formula_enrichment` 公式转 LaTeX、`TableFormer` 表格转 HTML 及元素级 `bbox` 坐标）。
   - **后续无痛替换/扩展**：跑通主线后，随时可在 `plugins/` 下平级新增 `Granite-Docling-MLX`（超快轻量 VLM）、`MinerU`、`Marker` 或 `PyMuPDF4LLM` 插件做对比实验，主干代码无需改动。

### 1.2 v1 范围与延后项

- **v1 必做闭环**：指定 PDF 样本 → 按页解析并落盘 `PageSlice` 分片缓存 → 渲染符合插件契约的纯净流式 HTML（含本地 KaTeX + `copy-tex` + 原页图弹层对照） → 本地轻量 Web 页面预览验收。
- **延后至 v2**：Web 书架拖拽上传首页、阅读进度自动记忆、`P0/P1/P2` 抢占队列与 `SSE + IntersectionObserver` 滚动实时解锁。
- **延后至 v3**：EPUB / URL / Markdown 多格式适配器、千页教材专属排版精修（边栏注记、定理习题样式、复杂跨页合段）、全文搜索与静态站点打包导出。

---

## 2. 核心接口与数据结构规格

### 2.1 可插拔解析器协议（`adapters/pdf/plugin_base.py`）

```python
class PdfParserPlugin(Protocol):
    name: str  # 如 "docling"

    def load(self) -> None:
        """预加载模型并常驻内存，供后续按页或小批次重复调用"""

    def parse_pages(
        self, pdf_path: Path, page_numbers: list[int]
    ) -> list[PageSlice]:
        """仅解析指定页码（1-based），返回统一格式的 PageSlice 列表"""
```

首发实现 `DoclingParserPlugin`：
- 初始化 `DocumentConverter`（启用 `do_formula_enrichment=True`、`do_table_structure=True`）并在进程生命周期内复用。
- 将 `DoclingDocument` 中的标题、正文段落、行内/独立公式、图片框（由 `pypdfium2` 按 `bbox` 裁剪高清 WebP）与表格映射为标准 `Block` 列表。

### 2.2 页分片中间表示（`core/models.py`）

```python
class BlockType(str, Enum):
    HEADING = "heading"       # 标题 (level: 1..4)
    PARAGRAPH = "paragraph"   # 正文段落 (含行内文本与 <math id="m1"/> 公式占位)
    EQUATION = "equation"     # 独立公式块 (latex + 可选编号 + 可选兜底裁图)
    CODE = "code"             # 代码/伪代码块
    FIGURE = "figure"         # 插图 (裁图相对路径 + caption)
    TABLE = "table"           # 表格 (标准 HTML <table> + caption)
    LIST = "list"             # 有序/无序列表

class InlineMath(BaseModel):
    latex: str

class Block(BaseModel):
    id: str                           # 如 "p0003-b04"
    type: BlockType
    level: int | None = None
    html: str = ""                    # 安全的内联 HTML，行内公式以 <math id="m1"/> 引用
    inline_math: dict[str, InlineMath] = {}
    latex: str | None = None          # 独立公式 LaTeX
    image_path: str | None = None     # 插图或兜底裁图相对路径
    caption: str | None = None
    bbox: tuple[float, float, float, float] | None = None

class PageSlice(BaseModel):
    page_num: int                     # 1-based PDF 页码
    parser_name: str                  # 产出该分片的插件标识 (如 "docling")
    page_image: str                   # 原页对照底图相对路径 (如 "assets/pages/p0003.webp")
    blocks: list[Block]
```

### 2.3 本地持久化分片目录（存放于 `local/store/`，调试临时产物放 `tmp/`）

```text
local/store/14-attention-is-all-you-need/
  meta.json                  # 文档标题、总页数、原书书签目录 (TOC)、源文件哈希
  pages/
    p0001.json               # 单页 PageSlice 缓存（已存在则免重跑，直接走毫秒级 HTML 渲染）
    p0002.json
  assets/
    pages/p0001.webp         # pypdfium2 毫秒级导出的原页清晰对照底图
    crops/p0003-fig01.webp   # 按解析器 bbox 裁剪出的高清插图
```

### 2.4 HTML 渲染契约与轻量本地阅读服务

- **HTML 渲染器（`renderer/html_renderer.py`）**：
  - 顶层 `<main> -> <article> -> <section class="page-slice" id="page-3">` 自然流式 DOM，零 `iframe`、零 `Shadow DOM`。
  - 所有行内公式 `<span class="math-inline notranslate" translate="no">`、独立公式块、代码块及页码微标双重锁定不可译标记，确保双语翻译插件只翻自然语言正文。
  - 本地离线打包 `KaTeX` 核心与 `copy-tex` 扩展：浏览器框选段落 `Cmd+C` 自动还原 `$...$` LaTeX 源码。
  - 每个页片侧边带极淡的 `p.3` 按钮（`user-select: none`），点击用原生 `<dialog>` 弹出该页原 PDF 图像比对。
- **运行入口（`app/server.py` + `app/cli.py`）**：
  - `uv run readweb parse local/14-attention-is-all-you-need.pdf [--pages 1-5]`：调用默认插件增量生成页分片缓存。
  - `uv run readweb serve`：启动本地 `FastAPI` 阅读服务（`http://127.0.0.1:8000`），列出已解析文档并在浏览器中提供完整流式网页阅读（避免本地 `file://` 协议对浏览器插件的权限阻碍，且直接作为 v2 Web 工作台底座）。

---

## 3. 直线交付任务清单（Tasks）

- [ ] **Task 1：工程骨架、数据模型与分片存储**
  - 用 `uv` 初始化 Python 3.12 项目（`pyproject.toml`），搭建 `src/readweb/{core,adapters,renderer,app}` 目录结构。
  - 实现 `PageSlice` / `Block` 数据模型、`local/store/` 分片缓存读写，以及 `PdfParserPlugin` 协议接口与插件注册表。
- [ ] **Task 2：首发 `Docling` 解析插件与 `pypdfium2` 图像链路**
  - 实现 `pypdfium2` 文档元信息/目录提取与原页 WebP 渲染。
  - 实现 `DoclingParserPlugin`（支持 `page_range` 增量解析、公式 LaTeX 提取、表格 HTML 转换及插图按 `bbox` 裁剪），先拿 `14-attention-is-all-you-need.pdf` 前 5 页跑通 `pages/p0001..0005.json` 落盘。
- [ ] **Task 3：插件友好 HTML 渲染器与本地 Web 阅读路由**
  - 打包本地离线 `KaTeX`（含 `copy-tex`），编写响应式学术/书籍排版 CSS（明暗自适应）、`PageSlice` -> HTML 模板渲染、原页 `<dialog>` 对照脚本，以及 `FastAPI` 本地服务路由。
- [ ] **Task 4：`local/` 三篇论文全量跑通与真实插件验收**
  - 全量跑通 `14-attention-is-all-you-need.pdf`、`20-coffee-automaton.pdf`、`23-scaling-laws-neural-language-models.pdf`。
  - 验收标准：
    1. 在浏览器开启**沉浸式翻译**：双栏论文已转为单列流式段落，中英逐段对齐自然，行内与独立公式无一被破坏或吞字。
    2. 框选含公式段落按 `Cmd+C`，粘贴文本中公式自动还原为标准 `$...$` LaTeX。
    3. 点击任意页旁微标可秒开原 PDF 页面图像核对图表与公式细节。
