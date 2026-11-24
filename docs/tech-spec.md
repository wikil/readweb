# ReadWeb 技术栈与设计规范（Tech Stack & Design Spec）

状态：v1.1 基线（经联网核实版本、许可证、行内公式管线与浏览器扩展兼容性）
关联文档：[docs/design.md](design.md) ｜ [docs/v1-plan.md](v1-plan.md)

---

## 1. 运行环境与后端技术栈

结合本机硬件（**Apple M5 Pro / 48GB 统一内存 / macOS arm64**）及最新开源生态核实，确立如下技术基线：

| 层级 | 选型与版本基线 | 选型依据与联网核实结论 |
|---|---|---|
| **Python 版本** | **Python `3.12`**（通过 `.python-version` 锁定） | ⚠️ **环境收敛**：macOS 不同终端环境下系统 `/usr/bin/python3`（`3.9`）与 Homebrew `python3`（`3.15`，部分视觉库尚无预编译 wheel）并存；本机 `uv` 已内置 `3.12.12`，通过 `.python-version` 统一锁定 `3.12` 最稳妥。 |
| **包管理与构建** | **`uv` (`>=0.9`)** + **`hatchling`**（`src/readweb` 标准布局） | 单一 `pyproject.toml` + `uv.lock` 管理全部依赖、脚本入口与可选插件组。 |
| **代码质量工具** | **`ruff`**（Lint + Format）+ **`pyright`**（类型检查） | 统一使用 `ruff` 替代 Black/isort/Flake8；明确选用 `pyright` 对核心数据模型与协议接口执行严格类型检查。 |
| **PDF 探针与光栅化** | **`pypdfium2` (`>=5.0`)** + **`Pillow`** | ⚠️ **许可证排雷**：放弃 `PyMuPDF`（GNU AGPL-3.0 强传染协议），改用基于 Google PDFium 的 **`pypdfium2`（Apache-2.0 / BSD 宽松协议）**——它本身已是 `Docling` 底层依赖，支持高速页面转 PIL/WebP、书签目录（`get_toc()`）提取及坐标裁图。 |
| **首发 PDF 解析插件** | **`docling` (`>=2.18`)**（MIT 协议，含标准管线与 `Granite-Docling-MLX` VLM 管线） | ⚠️ **行内公式关键核实**：Docling 默认模块化管线的 `do_formula_enrichment` 仅识别独立 `FORMULA` 块，易漏转句内数学符号；而其内置的 **`VlmPipeline`（`Granite-Docling-258M-MLX`）** 支持端到端同时将**行内与独立公式**转为 LaTeX 且支持 Apple MLX 加速。v1 启动首步即实测两条管线的行内公式质量与单页耗时，择优定为默认配置（备选宽松协议插件：`Marker`）。 |
| **Web 服务与实时推送** | **`FastAPI` (`>=0.115`)** + **`uvicorn`** + **`Jinja2`** | 原生异步支持，v1 承载本地网页阅读与静态资源服务，v2 无缝承载文件上传队列与 `StreamingResponse`（SSE 渐进解锁推送）。 |
| **数据校验与存储** | **`Pydantic v2`** + 内容寻址文件分片（v2+ 可选 `SQLite`） | 文档按内容短哈希标识，分片按解析器隔离序列化至 `local/store/<doc_id>/slices/<parser_id>/`。 |

> **开源协议合规红线**：主干核心依赖一律限定在 **MIT / Apache-2.0 / BSD** 等宽松许可证范围内；若后续实验引入 AGPL 类可选解析插件（如 `MinerU` 部分组件或 `PyMuPDF4LLM`），必须通过独立可选依赖组及子进程边界严格隔离，绝不混入主包依赖。

---

## 2. 前端与运行期架构规范（面向浏览器插件的“零冲突”准则）

### 2.1 坚决不采用 Virtual DOM 框架（React / Vue）渲染阅读区

经技术验证，以 **沉浸式翻译（Immersive Translate）**、Chrome 原生翻译为代表的浏览器扩展，会直接遍历真实 DOM 并在 `<p>` 内包裹或插入 `<span/font>` 译文节点。若阅读区由 React / Vue 等维护内存虚拟 DOM 树的框架接管，任何组件重渲染或卸载都会触发经典的节点引用错位崩溃：
> `DOMException: Failed to execute 'removeChild' on 'Node': The node to be removed is not a child of this node.`

因此前端确立 **“服务端语义 HTML + 原生现代 CSS + 极轻量原生 ES Module 脚本”** 路线（零 Node.js 打包构建链路）：

1. **单向不可逆 DOM 解锁（One-Way Unlock）**：
   - 未解锁分片以 `<section class="slice-placeholder" translate="no">` 按原页真实宽高比渲染清晰原页图占位；
   - 解析完成后，前端接收服务端渲染好的干净 HTML 片段，执行**唯一一次**节点替换（相邻跨页断段在接入时合并至同一 `<p>`）；
   - 一旦解锁为正文 DOM，框架绝不再重刷该区域——既让沉浸式翻译的 `MutationObserver` 自动感知新段落并立即翻译，又杜绝冲掉已生成的双语译文或划词高亮。
2. **原生浏览器组件优先**：
   - 原页图像核对弹层直接使用 HTML5 原生 `<dialog>`（自带焦点管理、`Esc` 关闭与 `::backdrop` 遮罩）；
   - 视口滚动探测直接使用原生 `IntersectionObserver`；
   - 折叠目录在窄屏下优先利用 `<details>/<summary>` 渐进增强。
3. **渐进解锁关键工程约束（v2 落地规范备忘）**：
   - **推理进程隔离**：CPU / MPS / MLX 模型推理属于计算密集阻塞操作，严禁直接跑在 FastAPI `asyncio` 事件循环内，必须放入独立工作进程池（`ProcessPoolExecutor` 或独立 Worker 子进程）执行。
   - **视口滚动锚定**：占位图替换为流式 HTML 前后高度会发生变化，需配合 CSS `overflow-anchor` 及以当前视口锚点为基准的滚动偏移补偿，防止阅读视线跳动。
   - **稳定 URL 与无书签退化**：阅读路由采用内容哈希 ID（如 `/read/attention-a1b2c3d4`），确保 Hypothesis 等批注插件跨会话精准定位；对不含书签目录（TOC）的 PDF，初始退化展示页码导览并在解析过程中渐进提取章节标题补全目录。

### 2.2 数学公式与代码渲染规范

- **首发公式引擎**：本地离线打包 **`KaTeX`（`v0.19.1` 最新稳定版）+ 官方 `contrib/copy-tex` 扩展**（统一存放于 `src/readweb/renderer/static/vendor/katex/`，绝不依赖外网 CDN）。
  - *注*：现代浏览器已全面原生支持 MathML Core（可通过 `Temml` 输出），当前首发选 `KaTeX` 取其跨浏览器像素级排版一致性，同时在代码层收口为单一渲染函数，保留平滑切换能力。
- **容错兜底**：KaTeX 渲染统一开启 `throwOnError: false`，个别 OCR 残损的 LaTeX 语法以柔和琥珀色源码提示展示，绝不导致整页脚本中断；独立公式旁提供一键切换查看原书裁剪图。
- **插件隔离铁律**：
  - 行内公式：`<span class="math-inline notranslate" translate="no" data-latex="...">...</span>`（必须嵌在 `<p>` 内，使翻译插件将其视为句内不可译名词保留语序）。
  - 独立公式、代码块、公式编号、页码锚点按钮：一律添加 `translate="no" class="... notranslate"`，且页码等非正文微标附加 `user-select: none` 防止污染划词与复制。

---

## 3. 阅读界面视觉与双语排版设计规范（UI & Typography System）

ReadWeb 的核心界面必须在 **“英文原貌深读”** 与 **“沉浸式翻译注入后的英中双语对照”** 两种形态下都具备纸质出版物级别的耐读度。

### 3.1 字体栈（中西文混排光学平衡）

全部优先调用系统高质量内置字体与优雅回退，避免加载几十 MB 中文字体包阻塞首屏：

```css
:root {
  /* 正文衬线栈：西文书卷感衬线 + 中文思源/宋体系平滑衔接 */
  --font-serif: Charter, "Source Serif 4", Newsreader, Georgia,
                "Source Han Serif SC", "Noto Serif SC", "Songti SC", serif;

  /* 界面与目录无衬线栈 */
  --font-sans: -apple-system, BlinkMacSystemFont, "Inter", "PingFang SC",
               "Hiragino Sans GB", sans-serif;

  /* 代码与伪代码等宽栈 */
  --font-mono: ui-monospace, "SF Mono", Menlo, Monaco, Consolas, monospace;
}
```

### 3.2 版心尺度与双语呼吸感（Measure & Rhythm）

英文最佳单行长度为 `60–72` 字符，而中文方块字视觉密度高，过宽易串行、过窄则英文频繁断行。兼顾单语及上下双语对照的基准参数如下：

- **正文最大行宽（Measure）**：直接采用字符相对单位 **`max-width: 66ch`**（在 `18px` 衬线字体下约合 `620–660px`），水平居中，两侧留出充裕呼吸留白（侧边容纳页码微标轨道与桌面端可收起目录栏）。
- **字号与行高**：
  - 桌面端正文字号：`1.125rem`（以根字号 `16px` 计即 `18px`）；移动端（`< 640px`）：`1.03125rem`（`16.5px`）。
  - 正文行高（`line-height`）：`1.72`（兼顾西文上下延展字母、行内上下标数学公式不撑裂行距、以及插件插入中文段后的方块字行间呼吸感）。
  - 段落间距：`1.1em`，层级清晰且当双语插件在每段下方插入译文块时不会显得松散脱节。

### 3.3 纸感护眼色彩令牌（Color Tokens & Dark Mode）

拒绝纯白（`#FFFFFF`）配纯黑（`#000000`）的高眩光对比；深色模式专门降低文字纯白度以抵消亮字在暗底上的**光晕膨胀效应（Irradiation）**：

| 语义 Token | 浅色模式（Warm Paper 暖纸） | 深色模式（Soft Ink 柔墨） | 用途说明 |
|---|---|---|---|
| `--bg-canvas` | `#FAF8F5` | `#161618` | 阅读主画布底色，长时阅读不刺眼 |
| `--bg-surface` | `#F2EFE9` | `#1F1F23` | 侧边目录栏、代码块底色、弹层卡片 |
| `--text-primary` | `#1C1B18` | `#E4E4E7` | 正文主色（柔黑 / 柔银白，消除眩光） |
| `--text-secondary` | `#65625B` | `#9E9EA8` | 图注、章节眉题、次要说明文字（满足 `>= 4.5:1` 对比度） |
| `--text-faint` | `#948E83` | `#6E6E7A` | 页边页码微标静默态；`:hover` / `:focus-visible` 时提升至 `--text-primary`（对比度 `> 7:1`）确保可交互清晰度 |
| `--border-subtle` | `#E6E1D8` | `#2C2C32` | 分隔线、表格边框、目录分割 |
| `--accent` | `#9A4A17` | `#E08A4B` | 链接、当前目录高亮、原页定位框强调色 |

- **深色模式下的科研插图保护**：学术论文与教材中的坐标图、示意图切勿粗暴全局 `filter: invert(1)`（会导致热力图与多色曲线颜色失真）；在深色模式下统一给透明/白底插图赋予柔和暖灰衬底（`#EAE8E3`）与细圆角内边距，既不刺眼又保真图表原色。

---

## 4. 代码工程约定

1. **配置单一入口**：所有工具配置（`uv`、`ruff`、`pyright`、`pytest`、脚本入口 `readweb`）收敛于根目录唯一 `pyproject.toml`，不散落多余配置文件。
2. **目录边界清晰**：
   - `src/readweb/core/`：纯数据结构（`Slice`, `Block`, `InlineRun`）与内容寻址分片存储，不依赖 Web 框架或具体解析器。
   - `src/readweb/adapters/`：文档探针、光栅化裁图与纯解析插件实现（`adapters/pdf/plugins/`）。
   - `src/readweb/renderer/`：跨页合段组装、Jinja2 模板与静态资产（`static/{style.css, reader.js, vendor/katex/}`）。
   - `src/readweb/app/`：FastAPI 路由与 CLI 薄封装。
3. **契约与快照测试策略**：使用 `pytest` 对核心不变量做自动化断言（所有公式/代码/页码微标必带 `translate="no"` 与 `notranslate`、坐标归一化在 `[0, 1]` 区间、跨页断句正确合并），并保留样本典型页的 HTML 结构快照以便日后横向切换解析插件时直观回归对比。
