# ReadWeb 技术栈与设计规范（Tech Stack & Design Spec）

> **状态**：生效中（v1.4 基线）——项目技术选型、许可证合规红线与浏览器插件零冲突前端规范，持续生效（v2 增量依赖、流式导入与安全基线见 [docs/v2-plan.md](v2-plan.md)）。

基线修订：v1.4 随 design.md v1.4 / v1-plan.md v1.5 同步（公式渲染路线由 Task 0b 胜出方案决定、远程插件仅对实测端点声明兼容、bbox 相对最终可见原页图归一化、补齐双向边界扣留与误删检测契约）；v1.3 缓存命名空间改为兼容版本、raw / slices 分层、引擎输出清洗、章节级文档身份与冻结章节、版本下限由 spike 实测锁定、深色模式裁图分类。
关联文档：[docs/design.md](design.md) ｜ [docs/v1-plan.md](v1-plan.md) ｜ [docs/v2-plan.md](v2-plan.md)

---

## 1. 运行环境与后端技术栈

以开发基准机（**Apple M5 Pro / 48GB 统一内存 / macOS arm64**）为参照、兼顾 Windows / Linux 部署及最新开源生态核实，确立如下技术基线：

| 层级 | 选型与版本基线 | 选型依据与联网核实结论 |
|---|---|---|
| **Python 版本** | **Python `3.12`**（通过 `.python-version` 锁定） | ⚠️ **环境收敛**：macOS 不同终端环境下系统 `/usr/bin/python3`（`3.9`）与 Homebrew `python3`（`3.15`，部分视觉库尚无预编译 wheel）并存；本机 `uv` 已内置 `3.12.12`，通过 `.python-version` 统一锁定 `3.12` 最稳妥。 |
| **包管理与构建** | **`uv` (`>=0.9`)** + **`hatchling`**（`src/readweb` 标准布局） | 单一 `pyproject.toml` + `uv.lock` 管理全部依赖、脚本入口与可选插件组。 |
| **代码质量工具** | **`ruff`**（Lint + Format）+ **`pyright`**（类型检查） | 统一使用 `ruff` 替代 Black/isort/Flake8；明确选用 `pyright` 对核心数据模型与协议接口执行严格类型检查。 |
| **PDF 探针与光栅化** | **`pypdfium2` (`>=5.0`)** + **`Pillow`** | ⚠️ **许可证排雷**：放弃 `PyMuPDF`（GNU AGPL-3.0 强传染协议），改用基于 Google PDFium 的 **`pypdfium2`（Apache-2.0 / BSD 宽松协议）**——它本身已是 `Docling` 底层依赖，支持高速页面转 PIL/WebP、书签目录（`get_toc()`）提取及坐标裁图。 |
| **首发 PDF 解析插件** | **`docling`**（MIT 协议，含标准管线与 `Granite-Docling-MLX` VLM 管线；Granite-Docling 需要较新版本，**版本下限由 Task 0a 按实测锁定于 `uv.lock`**，模型 revision 写入插件 `config_hash`） | ⚠️ **行内公式关键核实**：Docling 默认模块化管线的 `do_formula_enrichment` 仅识别独立 `FORMULA` 块，易漏转句内数学符号；而其内置的 **`VlmPipeline`（`Granite-Docling-258M-MLX`）** 支持端到端同时将**行内与独立公式**转为 LaTeX 且支持 Apple MLX 加速。v1 启动首步即实测两条管线（及远程 API 候选）的正文保真、行内公式质量与单页耗时，择优定为默认配置。注意：`Marker` 代码为 **GPL-3.0**、模型权重为修改版 Open RAIL-M，并非宽松协议，只能作为隔离子进程的参照插件。 |
| **远程解析引擎（可选）** | 第三方解析 API / 自托管解析服务（v1 首发候选：`OXR Free API`，纯 `httpx` 调用，预留 `base_url` / `api_key` 配置口，**仅对实际测过的端点声明兼容**） | 与本地引擎实现同一 `PdfParserPlugin` 协议，声明 `remote=True`、`privacy_notice` 与并发上限；首次启用时必须明示文档内容会上传给第三方（及免费接口可能用于模型改进等条款），凭据只保存在本地配置，且 Free API 仅作可选实验/个人引擎而非唯一默认引擎。 |
| **Web 服务与实时推送** | **`FastAPI` (`>=0.115`)** + **`uvicorn`** + **`Jinja2`** | 原生异步支持，v1 承载本地网页阅读与静态资源服务，v2 无缝承载文件上传队列与 `StreamingResponse`（SSE 渐进解锁推送）。 |
| **数据校验与存储** | **`Pydantic v2`** + 内容寻址文件分片（v2+ 可选 `SQLite`） | 文档以源文件 sha256 前 12 位标识（与文件名无关），导入时复制源文件入库；分片按 `<engine>@<compat_version>-<config_hash>` 隔离（补丁升级不使缓存失效，精确版本记录在分片内），引擎原始结果存 `raw/`、归一化结果存 `slices/`（可从 `raw/` 重算），全部原子写入（存储结构见 v1-plan §2.4）。 |
| **公式渲染与语种推断** | **`latex2mathml`**（MIT，服务端直出原生 MathML Core 并经 XML 节点/属性白名单重建）+ **`langdetect`**（Apache-2.0，正文语种抽样推断） | Task 0b 实测拍板：KaTeX 默认输出在 `textContent` 中使公式文本重复 3 次，而服务端原生 MathML 仅出现 1 次且彻底消除前端渲染竞态；复制通过轻量化 `copy` 事件在选区副本上还原 `$...$` / `$$...$$`；语种推断确保英文论文自动触发沉浸式翻译与 Chrome 内置翻译。 |
| **HTML 清洗** | **`nh3`**（MIT，Rust `ammonia` 的 Python 绑定） | 解析引擎产出的 `table_html` 等 HTML 片段视为不可信输入，按白名单清洗后才进入模板；链接协议限定 `http` / `https` / `mailto` / `#`。 |

> **开源协议合规红线**：主干核心依赖一律限定在 **MIT / Apache-2.0 / BSD** 等宽松许可证范围内；若后续实验引入 AGPL 类可选解析插件（如 `MinerU` 部分组件或 `PyMuPDF4LLM`），必须通过独立可选依赖组及子进程边界严格隔离，绝不混入主包依赖。

---

## 2. 前端与运行期架构规范（面向浏览器插件的“零冲突”准则）

### 2.1 坚决不采用 Virtual DOM 框架（React / Vue）渲染阅读区

经技术验证，以 **沉浸式翻译（Immersive Translate）**、Chrome 原生翻译为代表的浏览器扩展，会直接遍历真实 DOM 并在 `<p>` 内包裹或插入 `<span/font>` 译文节点。若阅读区由 React / Vue 等维护内存虚拟 DOM 树的框架接管，任何组件重渲染或卸载都会触发经典的节点引用错位崩溃：
> `DOMException: Failed to execute 'removeChild' on 'Node': The node to be removed is not a child of this node.`

因此前端确立 **“服务端语义 HTML + 原生现代 CSS + 极轻量原生 ES Module 脚本”** 路线（零 Node.js 打包构建链路）：

1. **单向不可逆 DOM 解锁（One-Way Unlock）**：
   - 未解锁分片以 `<section class="slice-placeholder" translate="no">` 按原页真实宽高比渲染清晰原页图占位；
   - 解析完成后，**服务端**负责拼好跨页缝合后的干净 HTML 片段；未闭合的尾段先扣留，等下一页就绪后合并成完整段落（尾段扣留，见 design.md §2.2）；
   - 前端先在 `<template>` 中完成 KaTeX 渲染，片段完全定型后再执行**唯一一次**节点插入；
   - 一旦解锁为正文 DOM，就绝不再重刷该区域——既让沉浸式翻译的 `MutationObserver` 自动感知新段落并立即翻译，又杜绝冲掉已生成的双语译文或划词高亮。
2. **原生浏览器组件优先**：
   - 工作台的原页查看器由桌面右侧粘滞分栏和原生 `<dialog>` 复用。正文保留窗口滚动，原页独立滚动。切换到窄屏或从弹层固定到右侧时，按物理页和页内比例恢复视口及缩放状态。原页反查复用 CSS Custom Highlight 和正文外的 `#note-overlay`，不修改正文 DOM。详见[原页对照方案](pdf-compare-plan.md)。
   - 视口滚动探测直接使用原生 `IntersectionObserver`；
   - 折叠目录在窄屏下优先利用 `<details>/<summary>` 渐进增强。
3. **渐进解锁关键工程约束（v2 落地规范备忘）**：
   - **推理隔离与按引擎并发**：本地 CPU / MPS / MLX / CUDA 推理属于计算密集阻塞操作，严禁跑在 FastAPI `asyncio` 事件循环内，必须放进独立 Worker 子进程；本地加速器引擎只开**单个 Worker**（多进程争抢同一加速器没有收益）。远程 API 引擎按自身声明的 `max_concurrency` 异步并发请求。
   - **视口滚动锚定**：占位图替换为流式 HTML 前后高度会发生变化，需配合 CSS `overflow-anchor` 及以当前视口锚点为基准的滚动偏移补偿，防止阅读视线跳动。
   - **稳定 URL 与无书签退化**：阅读路由以章节为单元、以内容哈希寻址（如 `/read/8f3c2a19d4e1/ch03-...`），章节划分导入即冻结；每个章节页在 `<head>` 声明精确到章节的 `dc.identifier`，并以 `dc.relation.ispartof` 指向整本书，确保 Hypothesis 等批注插件跨会话、跨端口精准定位且不跨章串扰；对不含书签目录（TOC）的 PDF，按固定页数分组作为章节并永久保持，解析中提取到的标题只补全侧边导航，不重新分组。

### 2.2 数学公式与代码渲染规范

- **已拍板公式引擎（Task 0b 胜出：服务端原生 MathML Core）**：
  - 由服务端通过 `latex2mathml`（前置处理 `aligned`/`align`/`gather` 环境并提取 `\tag{...}`）直出浏览器原生 MathML，再经 XML 节点/属性白名单重建后内联输出——彻底消除前端渲染竞态与 KaTeX HTML+MathML 双层导致的 `textContent` 重复问题；`Cmd+C` 复制由 `reader.js` 操作选区副本还原行内 `$...$` 与独立 `$$...$$` LaTeX，不改动活动 DOM。
  - 若单个公式转换失败，独立公式按需退回 `/assets/<doc_id>/<ns>/block/<id>` 原页裁图展示（平时不预生成公式裁图），行内公式以柔和琥珀色源码提示展示，绝不中断整页渲染。
- **安全与容错**：服务端 MathML 经 XML 节点与属性白名单重建（禁用链接与脚本等危险节点），公式长度上限 8192；单个转换失败的独立公式按需回退至原页裁图展示，行内公式以柔和琥珀色源码提示展示，绝不导致整页渲染中断；独立公式旁提供一键切换查看原页定位。
- **插件隔离铁律**：
  - 行内公式：`<span class="math-inline notranslate" translate="no" data-latex="...">...</span>`（必须嵌在 `<p>` 内，使翻译插件将其视为句内不可译名词保留语序）。
  - 独立公式、代码块、公式编号、页码锚点按钮：一律添加 `translate="no" class="... notranslate"`。
  - 页码锚点等非正文标记必须**不含文本节点**，显示文字由 CSS `::before { content: attr(data-label) }` 生成（单靠 `user-select: none` 挡不住插件读取 `textContent`），以免污染翻译、复制与批注锚点。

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
- **深色模式下的纯文字裁图**：`FallbackBlock`、尾段扣留示意等纯文字区域的原页裁图没有色彩信息需要保真，可用 `filter: invert(1) hue-rotate(180deg)` 并适度降低亮度融入暗底，避免一块块刺眼白斑；由归一化层在裁图元素上标注 `data-crop-kind="text|graphic"` 区分，含图形的裁图沿用上一条暖灰衬底方案。

---

## 4. 代码工程约定

1. **配置单一入口**：所有工具配置（`uv`、`ruff`、`pyright`、`pytest`、脚本入口 `readweb`）收敛于根目录唯一 `pyproject.toml`，不散落多余配置文件。
2. **目录边界清晰**：
   - `src/readweb/core/`：纯数据结构（`Slice`, `Block`, `InlineRun`）与内容寻址分片存储，不依赖 Web 框架或具体解析器。
   - `src/readweb/adapters/`：文档探针、光栅化裁图与纯解析插件实现（`adapters/pdf/plugins/`，本地与远程引擎；插件只识别，不过滤、不裁图）。
   - `src/readweb/pipeline/`：解析编排与核心归一化层（页眉页脚过滤、标题校正、兜底裁图、续接信号、文本层完整性校验）；v2 调度器在此。
   - `src/readweb/renderer/`：章节组装、渲染时跨页缝合与尾段扣留、Jinja2 模板与静态资产（`static/{style.css, reader.js}`）。
   - `src/readweb/app/`：FastAPI 路由与 CLI 薄封装。
3. **契约与快照测试策略**：使用 `pytest` 对核心不变量做自动化断言（所有公式/代码/页码锚点必带 `translate="no"` 与 `notranslate`、页码锚点不含文本节点、相对最终可见原页图的坐标归一化在 `[0, 1]` 区间且覆盖旋转与非零 `CropBox`、跨页断句正确合并与首尾双向对称释放、无法结构化的区域必有兜底裁图、漏段与正文误删为页眉均触发可见告警、引擎 HTML 已清洗），并保留典型页的 HTML 结构快照，便于日后横向切换解析插件时直观回归对比。
4. **测试夹具与仓库红线**：入库的夹具与快照只来自自行合成的样例（`tests/fixtures/`，`.gitignore` 已对其中的 PDF 放行）；契约测试通过回放录制的 `PageResult` 运行，不依赖本地模型或远程 API。基于受版权保护样本（含 arXiv 论文与 TNoC）的产物、快照与公式金标一律只存 `local/`。
