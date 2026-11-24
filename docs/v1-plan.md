# ReadWeb v1 实施计划（极简内核与解析器插件实验）

所属纲领：[docs/design.md](design.md)
阶段定位：`v1` 最小核心验证版——**留足解析器插件实验空间，用最简代码把短篇论文变成插件友好的纯净网页**。
状态：待执行

---

## 1. v1 目标与边界

### 1.1 v1 要解决的核心问题

在不提前背负复杂书架 UI、复杂异步队列和冷门排版规则的前提下，快速跑通并验证整个产品的地基：
1. **选出最趁手的解析插件**：通过独立实验场横向实测多个开源 PDF 解析器在本机 Apple Silicon 上的真实表现（速度、内存、双栏顺序、公式 LaTeX 质量），并将解析层沉淀为**可随时热插拔替换的插件接口**。
2. **验证浏览器插件阅读体验**：将 `local/` 下的短篇学术论文按页转化为 `PageSlice` 分片缓存并渲染为网页，在浏览器中开启**沉浸式翻译**与划词插件，确认正文双语流畅、公式零破坏、`Cmd+C` 可复制 LaTeX、点击页码可看原页图核对。

### 1.2 v1 明确延后至 v2 / v3 的事项（保持极简）

- Web 拖拽上传书架首页、阅读进度持久化与 `SSE + IntersectionObserver` 滚动实时解锁 → **延至 v2**（但 v1 的存储和接口严格按单页分片 `PageSlice` 编写，为 v2 直接铺平道路）。
- 教材专属复杂精修（边栏羽毛笔注记分离、Small Caps 还原、跨页复杂定理合并）、全文搜索、EPUB/URL 多格式 → **延至 v3**。

---

## 2. 可插拔解析器设计（`PdfParserPlugin`）与实验空间

### 2.1 插件协议定义

所有 PDF 解析后端均实现统一的轻量协议，任何新发现的解析器只需新增一个单文件插件类即可接入评测或生产使用：

```python
class PdfParserPlugin(Protocol):
    name: str  # 如 "granite-docling-mlx", "docling", "mineru", "marker", "pymupdf4llm"

    def load(self) -> None:
        """预加载模型并常驻内存（避免渐进式按页调用时重复冷启动）"""

    def parse_pages(
        self, pdf_path: Path, page_numbers: list[int]
    ) -> list[PageSlice]:
        """仅解析指定页码（1-based），返回统一格式的页分片结构"""
```

### 2.2 候选解析器探索池（Parser Candidate Matrix）

结合当前开源生态与 Apple Silicon（`arm64` MPS / MLX）硬件特性，预留以下四类代表性候选插件供实验对比：

| 候选插件 | 技术路线 | 核心优势与适用场景 | 重点观察风险 |
|---|---|---|---|
| **`docling` + `granite-docling-mlx`** | IBM Docling + 258M 超小参数 VLM（原生 Apple `MLX` 加速） | 模型仅 ~258M，在 Mac 统一内存上单页推理极快，天然契合后续 v2“随滚动秒级解锁”；原生输出结构化 `DocTags`（含公式与表格） | 极端复杂多行嵌套公式的还原上限需实测 |
| **`docling`（标准管线）** | 版面分割 + TableFormer + 公式识别（MIT 协议） | 结构层次清晰、表格还原极强、带有精确元素级 `bbox` | 开启公式增强（`do_formula_enrichment`）后的单页耗时需实测 |
| **`mineru`（v2.5+）** | OpenDataLab 学术专用混合管线 / 1.2B VLM | 公认对双栏学术论文、密集行内/独立公式转 LaTeX 准确度最高 | 依赖较重，需验证单页增量调用开销与内存占用 |
| **`marker`** | Surya 版面/OCR + 公式模型（Apache 2.0） | 速度与质量均衡，去页眉页脚干净，原生支持 JSON/HTML/MD | 部分行内小公式可能漏转文本斜体，需对照样本检验 |
| **`pymupdf4llm`** | 纯 C 引擎数字原生字体/坐标启发式（零深度学习模型） | **毫秒级（~10ms/页）**、零显存占用，绝佳的基准对照（Baseline）与纯文本读物极速插件 | 复杂矢量/多行数学公式无法还原为标准 LaTeX |
| *扩展预留槽* | 如 `dots.ocr`（1.7B VLM）、`opendataloader-pdf` 或云端多模态 API | 插件接口完全开放，后续发现新秀可随时放进 `plugins/` 跑同一套测试 | — |

### 2.3 Stage 0：解析器实验场（Parser Lab）方案

在写死默认引擎前，先建一个轻量的 `experiments/parser_lab/` 实验跑分脚本，固定选取 **6 个高区分度测试页**进行横向打擂：

1. `14-attention-is-all-you-need.pdf` **p.3–p.4**：经典双栏 + 架构大图（Figure 1）+ Scaled Dot-Product Attention 矩阵公式 + 多头公式。
2. `20-coffee-automaton.pdf` **p.1–p.2**：标题摘要混合排版 + 物理微分/熵公式。
3. `23-scaling-laws-neural-language-models.pdf` **p.3–p.4**：密集行内幂律公式（带复杂上下标括号）+ 多子图图注。
4. *（加测摸底）* `The-Nature-Of-Computation.pdf` **p.100（印刷页 81）**：多重连加连乘公式与编号题。

**统一量化记录指标**（自动汇总至 `experiments/parser_lab/report.md` 并生成可视化对比网页）：
- **冷启动加载耗时（s）** 与 **热态单页平均耗时（s/page）**（决定能否支撑 v2 滚动实时解锁的关键指标！）
- **峰值内存占用（MB/GB）**
- **双栏阅读顺序正确率**（是否发生左右栏串行）
- **行内/独立公式 KaTeX 编译通过率与肉眼保真度**
- **插图 `bbox` 裁剪完整度**

---

## 3. v1 核心模块与数据结构规格

### 3.1 页分片中间表示（`core/models.py`）

保持极度精简，只留渲染与原页核对必需的字段：

```python
class BlockType(str, Enum):
    HEADING = "heading"       # 标题 (level: 1..4)
    PARAGRAPH = "paragraph"   # 正文段落 (含行内 HTML 文本与行内公式占位)
    EQUATION = "equation"     # 独立公式块 (latex + 可选编号 tag + 可选裁图路径)
    CODE = "code"             # 代码/伪代码块
    FIGURE = "figure"         # 插图 (裁图路径 + caption)
    TABLE = "table"           # 表格 (标准 HTML <table> 或降级裁图 + caption)
    LIST = "list"             # 列表项集合

class InlineMath(BaseModel):
    latex: str

class Block(BaseModel):
    id: str                           # 如 "p0003-b04"
    type: BlockType
    level: int | None = None          # 仅 heading 使用
    html: str = ""                    # 纯净内联文本，行内公式以 <math id="m1"/> 标记引用
    inline_math: dict[str, InlineMath] = {}
    latex: str | None = None          # 仅独立 equation 使用
    image_path: str | None = None     # figure 或降级公式/表格的相对裁图路径
    caption: str | None = None
    bbox: tuple[float, float, float, float] | None = None  # 原页归一化或 PDF 坐标 [x0, y0, x1, y1]

class PageSlice(BaseModel):
    page_num: int                     # 1-based PDF 页码
    parser_name: str                  # 产出该分片的解析器插件名
    page_image: str                   # 原页对照底图相对路径 (如 "assets/pages/p0003.webp")
    blocks: list[Block]
```

### 3.2 本地分片存储目录（持久化放 `local/store/`，临时调试放 `tmp/`）

```text
local/store/14-attention-is-all-you-need/
  meta.json                  # 文档标题、总页数、原书 TOC 书签树、源文件哈希
  pages/
    p0001.json               # 单页 PageSlice 缓存（改模板无需重跑解析；换解析器可对比覆盖）
    p0002.json
  assets/
    pages/p0001.webp         # PyMuPDF 毫秒级导出的原页对照图
    crops/p0003-fig01.webp   # 按 bbox 裁剪出的高清插图/兜底公式图
```

### 3.3 插件友好 HTML 渲染与极简本地预览服务

- **HTML 渲染器（`renderer/html_renderer.py`）**：
  - 输入 `meta.json` + 已解析的 `PageSlice` 列表，输出标准 `<article>` 网页。
  - 将 `<math id="m1"/>` 展开为 `<span class="math-inline notranslate" translate="no" data-latex="...">\(...\)</span>`；独立公式与代码块包裹 `translate="no" class="... notranslate"`。
  - 打包本地静态 `KaTeX`（含 `auto-render` 或直接精确节点渲染 + `copy-tex`），零外网 CDN 依赖。
  - 每个 `.page-slice` 侧边附带极淡的 `p.3` 微标（`user-select: none; translate="no"`），点击用原生 `<dialog>` 打开 `assets/pages/p0003.webp` 对照原页。
- **极简本地预览入口（`app/server.py` + `app/cli.py`）**：
  - CLI 调试命令：`uv run readweb parse local/14-attention-is-all-you-need.pdf --pages 1-15 --parser <name>`
  - 本地 Web 预览：`uv run readweb serve`（启动本地 FastAPI，通过 `http://127.0.0.1:8000` 列出已导入样本并直接在浏览器阅读——这样既避免 Chrome `file://` 扩展权限限制，又直接成为 v2 Web 工作台的前身）。

---

## 4. 分步执行清单（Tasks）

- [ ] **Task 1：工程初始化与骨架搭建**
  - 使用 `uv` 初始化 Python 3.12 项目（`pyproject.toml`），建立 `src/readweb/{core,adapters,renderer,app}` 与 `experiments/parser_lab/` 目录，拉取本地离线 KaTeX 静态资源。
- [ ] **Task 2：解析器插件实验场（Stage 0 打擂选型）**
  - 实现 `PdfParserPlugin` 协议及至少 2–3 个主力候选插件（优先测 `docling` / `granite-docling-mlx`、`mineru`、`marker` 及 `pymupdf4llm` 基线）。
  - 在 6 个固定高区分度测试页上跑完对比实验，产出 `experiments/parser_lab/report.md`，确定 v1 默认主力插件（其余保留为可选插件）。
- [ ] **Task 3：页分片缓存与原页/插图裁剪链路**
  - 实现 `PyMuPDF` 瞬时骨架提取（`meta.json` + 原页 WebP 导出）与基于解析器 `bbox` 的插图裁剪，打通 `PageSlice` JSON 持久化读写。
- [ ] **Task 4：插件友好 HTML 渲染器与本地 Web 阅读页**
  - 编写干净考究的学术/书籍响应式排版 CSS（支持明暗自适应）、KaTeX 渲染与 `copy-tex` 复制还原、`<dialog>` 原页核对弹层，以及 `FastAPI` 本地浏览路由。
- [ ] **Task 5：`local/` 三篇论文全量跑通与插件实测验收**
  - 完整解析并渲染 `14-attention-is-all-you-need.pdf`、`20-coffee-automaton.pdf`、`23-scaling-laws-neural-language-models.pdf`。
  - 浏览器实测验收清单：
    1. 开启沉浸式翻译双语模式：双栏论文已变为单列流式正文，译文逐段对齐，公式与编号无一被破坏或吞字。
    2. 框选含行内公式的句子按 `Cmd+C`，粘贴结果包含干净的 `$...$` LaTeX。
    3. 点击任意页微标可秒开原 PDF 页面图像核对图表与复杂公式。
