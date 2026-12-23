# ReadWeb 原 PDF 页面对照方案（Side-by-Side PDF Comparison & Bidirectional Sync）

> **状态**：已完成（2026-12-22，Phase 1a / 1b。Phase 2 留待后续迭代。三引擎验收记录见 `local/experiments/2026-12-22_pdf-compare-phase1b.md`，渲染基准见 `local/experiments/2026-12-17_pdf-compare-hq-render-bench.md`，评审原件见 `tmp/pdf-compare-opus-review.md`。）

所属纲领：[docs/design.md](design.md) ｜ 技术规范：[docs/tech-spec.md](tech-spec.md) ｜ 前置基线：[docs/reading-experience-plan.md](reading-experience-plan.md)

---

## 1. 背景与上下文（冷启动导读）

### 1.1 系统现状与前置基础

**ReadWeb** 将固定版面 PDF 转化为纯净、语义化、对浏览器扩展友好的流式网页。当前阅读工作台（`{% if workbench %}`）已具备以下前置能力，本方案直接在其上增量演进：

- **流式阅读与渐进解锁**：正文渲染在 `<main><article>` 中，沿用浏览器原生 `window` 滚动流；大部头文档按章切分，阅读视口触发 SSE 渐进解析，未解析页以 `#page-P` 占位（部分跨页边界段以 `section[data-slot]` 扣留占位）。
- **服务端页面图像与坐标底座**：后端已通过 `pypdfium2` 提供单页 WebP 渲染端点 `GET /assets/{doc_id}/pages/{page}`；归一化管线为绝大多数正文块输出 `data-page` 与归一化 `data-bbox`（基于 `pypdfium2` 的 `visible_bbox`，已统一处理 `/Rotate` 与 `/CropBox`，与 `meta.pages[].width_pt/height_pt` 同口径）。
- **既有阅读辅助模块**：左侧悬浮目录/笔记栏（`reader_toc.mjs`，宽屏停靠、窄屏切 `<dialog class="rail-drawer">`）、零 DOM 侵入的高亮与开放笔记（`reader_annotations.mjs`，基于 CSS Custom Highlight API 与 `#note-overlay` 覆盖层），以及单页原图模态弹窗 `<dialog id="original-dialog">`（[chapter.html](../src/readweb/renderer/templates/chapter.html#L89)、[reader.js](../src/readweb/renderer/static/reader.js#L6-L24)）。

### 1.2 要解决的核心痛点

流式重排虽然极大提升了阅读与翻译/查词体验，但在精读论文与教材时，**版面重排本身不可避免地丢失部分空间排版语境**，而现有 `<dialog id="original-dialog">` 远不足以支撑高频对照：

1. **空间布局与解析核对困难**：多栏排版、侧栏批注、定理/证明框、算法伪代码缩进、复杂合并单元格表格、图文并排/跨栏插图重排后失去原始视觉关系；偶发的双栏顺序交错或 OCR 误识/漏识也需要快速核对原页。
2. **模态弹窗阻断阅读**：现有原页弹窗打开后完全遮挡正文与双语译文，无法边读边对照，也无法随正文滚动连续跟随。
3. **缺乏双向块级联动与局部坐标盲区**：目前仅独立公式有「核对原式」按钮，不支持从原 PDF 反向定位正文；同时服务端存在两处坐标缺失——跨页缝合 `<p>` 丢失续页 `bbox`（[render.py:373-394](../src/readweb/renderer/render.py#L373-L394)），连续合并的 `ListBlock`（含整页参考文献）仅保留首条 `bbox`（[normalize.py:777-796](../src/readweb/pipeline/normalize.py#L777-L796)）。
4. **清晰度、缩放与深色护眼不足**：现有固定 `scale=2` 渲染在 Retina 屏分栏查看时偏软，无法缩放，深色模式下整张白页刺眼。

### 1.3 既有约束（设计红线）

1. **严守 `<article>` 零运行期 DOM 侵入**：绝不向 `<article>` 内部动态插入按钮、包装元素、class 或 inline style，保持 `MutationObserver`（含属性）计数严格为 **0**，确保与沉浸式翻译、划词词典、Hypothesis 及内置高亮 100% 兼容。
2. **保持 `<main>` 处于原生 `window` 滚动流**：不把正文塞进嵌套 `overflow: auto` 容器，避免破坏滚动锚定、SSE 解锁补偿、ScrollSpy、覆盖层及浏览器插件行为。
3. **仅工作台启用、渐进按需、零构建链**：功能限定在工作台（`{% if workbench %}`），绝不下载整本 `source.pdf`，不引入 `pdf.js` 重型包；关闭态下既有页面与全部契约测试 100% 零回归。

---

## 2. 核心概览（决策摘要）

### 2.1 一句话核心思路

在工作台右侧新增可开关、可拖拽宽度的**粘滞原 PDF 连续对照栏**（窄屏与“一瞥即关”快捷查看继续复用 `<dialog>`）；**直接复用服务端 `pypdfium2` WebP 管线做三档高清按需渲染**，配合单一布局控制器、文本点零跳动锚定与零冲突双向联动，让读者在不破坏翻译/批注生态的前提下“边读流式正文、边对照原 PDF”。

### 2.2 关键技术选型与交互变化

| 维度 | 核心方案 | 解决的痛点 / 关键收益 |
|---|---|---|
| **渲染路线** | 复用服务端 `pypdfium2` WebP，扩展现有端点支持 `?tier=std\|med\|hq&r=1`（2.0× / 2.6× / 3.5×）；前端按 `CSS 宽 × DPR × 缩放` 首次一次选档。不设进程内 LRU，靠 HTTP `immutable` 缓存 + 独立限流 `CapacityLimiter(2)`。 | 与解析阶段坐标 100% 同源，叠框/反查天然精确；纯 `<img>` 不污染 `Cmd+F` 与翻译插件；不阻塞正文占位图渲染，零删书竞态。 |
| **布局与防跳动** | 新增单一所有者 `reader_layout.mjs` 统筹四态（带 `1rem` 滞回）：`closed`（默认） / `dual`（`>=60rem` 左正文+右 PDF） / `triple`（`>=96rem` 三栏并存） / `modal`（窄屏弹层）。顶栏新增「原页对照」（快捷键 `P`）。 | 用 `caretPositionFromPoint` 锁住视线处文字，在同一任务内同步补偿滚动，开关分栏与拖拽分隔条时阅读位漂移 `< 2px`；避免多模块互抢布局与滚动条振荡。 |
| **PDF 查看体验** | 本章按真实宽高比构建虚拟化连续页流（Zero CLS，远离 6 页卸载）；采用布局宽度缩放（适应宽度 / 适应整页 / `− +` / `Ctrl/⌘+Wheel`）与 `(page, ny)` 锚定；提供「原色 / 夜间反相」两档护眼（仅滤 `<img>`）。 | 跨页图表/段落可连续对照；全缩放区间高亮框无漂移；`overscroll-behavior: contain` + 事件过滤确保 PDF 栏滚轮不带动正文、不干扰 SSE 解锁与批注聚焦。 |
| **双向联动与数据补齐** | 服务端补齐跨页缝合段续页坐标（`.page-marker[data-next-bbox]`）与列表逐项坐标（`ListItem.bbox`，`normalize.VERSION` 升至 `"10"`）。正向按统一焦点线（`FOCAL=0.22`）与块内比例跟随，手动浏览自动暂停并支持静置恢复；显式 Web→PDF 收敛为 `Alt+Click` / 划词「原页」（译文选区也可用） / `Shift+P` / 既有入口；反向 PDF→Web 支持正文定位、扣留段占位、未解析页触发 P0 与跨章共享页直达。 | 彻底打通参考文献与跨页段的双向定位；译文选区可直接查原页；视觉强调复用覆盖层与 `rw-flash`，`<article>` DOM 零改动。 |

### 2.3 核心取舍（Trade-offs）

1. **放弃 `pdf.js`，选服务端 WebP 分级渲染**：换来零前端重包、不拉整本 PDF、坐标 100% 同源与零文本层插件污染；代价是依赖服务端实时编码（Apple Silicon 实测 `med` 68–109 ms、`hq` 112–178 ms，且编码释放 GIL，实际流畅）。
2. **1280–1512px 笔记本开对照时收起左侧停靠栏**：为保证双栏下正文宽度（`>= 34rem`）与 PDF 清晰度，此宽度区间打开对照时左侧目录/笔记切入模态抽屉（无法同时盯着笔记列表与 PDF），`>= 1536px`（`96rem`）才三栏并存。
3. **取消正文普通单击定位**：为避免与高亮 250ms 单击编辑、取消选区、`popover="auto"` 轻关闭及触屏点按冲突，精准定位收敛为 `Alt/Option + Click`、划词工具条「原页」与 `Shift + P`。
4. **`normalize.VERSION` 从 `"9"` 升至 `"10"` 的一次性缓存重算**：升级后首次打开旧缓存章节，含 `raw/` 的页面会短暂显示占位并由调度器毫秒级本地重算（**不重跑 OCR 或付费 API**，既有高亮按引文锚定不受影响）。
5. **漏识审计延至 Phase 2**：放弃基于“未覆盖面积”的启发式虚线框审计（易在页眉页脚、图内文字上持续误报），待 Phase 2 直接利用服务端已有缺失词定位实现零误报标注。

### 2.4 分期交付范围

- **Phase 1a（骨架与高清渲染）**：后端三档分级渲染与独立限流 + `reader_layout.mjs` 布局状态机与文本点零跳动锚定 + 虚拟连续页流、缩放与护眼。
- **Phase 1b（双向联动与三引擎验收）**：`ListItem.bbox` 与跨页段续页坐标补齐 + 空间索引与正反向双向联动 + 划词/译文选区「原页」 + Chromium/Firefox/WebKit 三引擎契约验收。
- **Phase 2（后续迭代）**：基于服务端缺失词的精准漏识标注、PDF 拖拽平移与桌面双击缩放、双栏态非模态 `popover` 目录抽屉、PDF 栏快捷「换引擎重解析本页」。

---

## 3. 渲染后端：复用 `pypdfium2` WebP + DPR 感知分级渲染

### 3.1 路线选型与实测性能支撑

复用服务端 `pypdfium2` WebP 管线（放弃前端 `pdf.js` 与原生 `<iframe>`）：
- **坐标 100% 同源**：所有 `bbox` 均基于同一 `pypdfium2` `visible_bbox`（已含 `/Rotate` 与 `/CropBox`，经 `rotated.pdf` 实测与 `meta.pages[].width_pt/height_pt` 同口径），叠框与反查天然亚像素精确。
- **渐进按需与零插件污染**：仅拉取视口附近页面（实测 `std` 150–310 KB/页，`med` 206–413 KB/页，`hq` 303–591 KB/页）；纯 `<img>` 置于 `translate="no"` 侧栏，零文本节点污染 `Cmd+F` 或翻译扩展。
- **Apple Silicon 实测基准**（详见 `local/experiments/2026-12-17_pdf-compare-hq-render-bench.md`）：
  - `image()` 持有 `PDF_GATE` 仅 **10–20 ms/页**，不会拖慢远程 OCR 的 P0 取图；
  - 耗时集中在门外 WebP 编码（`std` 44–83 ms、`scale=2.6` 68–109 ms、`scale=3.5` 112–178 ms），且 Pillow WebP 编码**释放 GIL**（并发编码时事件循环 1 ms 心跳最大停顿 4.0 ms）。

### 3.2 后端端点与防竞态/限流契约

扩展现有端点 `GET /assets/{doc_id}/pages/{page}`（自动继承 [auth.py:184-226](../src/readweb/app/auth.py#L184-L226) 的鉴权、`Sec-Fetch-Site` 与 `CORP: same-origin` 防护）：

- **查询参数**：
  - `tier: Literal["std", "med", "hq"] = "std"`（非法值自动返回 `422`）：
    - `std`（`scale=2.0`，`quality=90`）：**完全沿用现有逻辑**（落盘 `<doc_id>/pages/pNNNN.webp`，经 `asset_commit` 落盘防墓碑复活）；
    - `med`（`scale=2.6`，`quality=88`，约 1592 px 宽，编码耗时仅为 `hq` 的 ~60%，精准覆盖 MBP 16" Retina 适应宽度）；
    - `hq`（`scale=3.5`，`quality=88`，约 2142 px 宽，覆盖 150%–300% 放大细节）。
    - 三档统一受现有 `4000 / max(page.get_size())` 上限保护，防止超大海报页 OOM。
  - `r: int = 1`（渲染版本号，配合 `immutable` 缓存头，后续调整 `scale`/`quality` 时只需升版本号，不污染旧缓存）。
- **Phase 1 不设进程内内存 LRU（P1-2）**：
  - 移除内存 LRU，彻底消除“编码期间删书导致 LRU 残留”的 TOCTOU 竞态与内存管理复杂度；依赖浏览器 `Cache-Control: private, max-age=31536000, immutable` 承担同/跨标签页复用。未来若多设备/弱机确实需要服务端缓存，再复用 `asset_commit`（在 `document_lock` 内检查墓碑）落盘。
- **独立限流 + 编码前二次断连检查（P1-3）**：
  - `std` 继续使用 `render_limiter = anyio.CapacityLimiter(4)`；
  - `med` / `hq` 使用**独立限流** `hq_render_limiter = anyio.CapacityLimiter(2)`，杜绝快速缩放或滚动时挤占正文占位图与 `std` 页图槽位；
  - 在 `image()` 返回后、进入耗时的 Pillow WebP 编码**之前**，以及返回响应之前，再次检查 `request.is_disconnected()` 与 `doc_id not in scheduler.tombstones`，用户滑走或删书时立即中止编码。
- **前端 DPR 感知一次到位选档（P1-1）**：
  - 计算目标物理像素宽度：`neededPx = stageCssWidth * devicePixelRatio * (visualViewport?.scale ?? 1)`；
  - **首次挂载即直选目标档位**（避免 Retina 屏每页先拉 `std` 再升级 `hq` 的双倍渲染）：
    - `neededPx <= stdWidth * 1.15` → `std`
    - `neededPx <= medWidth * 1.15` → `med`（URL `?tier=med&r=1`）
    - 否则 → `hq`（URL `?tier=hq&r=1`）
  - 仅在用户主动缩放导致跨档时（去抖 `250ms`），后台 `new Image()` 预加载新档并 `decode()` 完成后替换 `src`，零闪烁。

---

## 4. 布局状态机、单一所有者与零跳动锚定

### 4.1 单一所有者的布局控制器（解决 P0-1）

新增轻量模块 `src/readweb/renderer/static/reader_layout.mjs` 作为**全页布局状态的唯一所有者**，消除 `reader_toc.mjs` 与 `reader_compare.mjs` 的循环依赖与通知漏发：

- **输入**：`W = document.documentElement.clientWidth`（不读 `shell`）、`rem`、`compareOpen`、`compareRatio`、`dockOpen`（左栏停靠偏好）。
- **CSS 防滚动条跳变**：全局添加 `html { scrollbar-gutter: stable; }`，确保 Windows/Linux 经典滚动条在 `html:has(.rail-drawer[open]) { overflow: hidden; }` 触发时，`W` 不发生 ~15px 跳变。
- **带滞回（Hysteresis）的四态输出** `shell.dataset.layout ∈ {"closed", "dual", "triple", "modal"}`：

| 形态 (`data-layout`) | 进入条件 | 退出条件 | `.reader-shell` 列布局 | 左侧栏（目录/笔记）行为 |
|---|---|---|---|---|
| **`closed`**（默认） | `compareOpen=false` | `compareOpen=true` | `1fr min(66ch, calc(100% - 3rem)) 1fr`（与现有一字不差） | `reader_toc` 沿用现有 `left >= 15rem` 判定 |
| **`dual`**（双栏停靠） | `compareOpen=true` 且 `W >= 60rem`（满足正文列 `>= 34rem`；`60–72rem` 区间默认比例降为 `40%`，`>= 72rem` 默认 `46%`） | `W < 59rem` 或满足 `triple` | `minmax(34rem, 1fr) 6px var(--compare-width)`（`<main>` 在第 1 列居中，最大宽 `min(66ch, calc(100% - 2.5rem))`；分隔条第 2 列；`#pdf-compare` 第 3 列 `position: sticky; top: var(--bar-height); height: calc(100dvh - var(--bar-height))`） | 切入 `<dialog class="rail-drawer">` 抽屉态（见 §2.3 取舍） |
| **`triple`**（超宽三栏） | `compareOpen=true` 且 `dockOpen=true` 且 `W >= 96rem` 且 `W - compareWidth - 15rem >= 36rem` | `W < 95rem` 或 `W - compareWidth - 15rem < 35rem` 或 `dockOpen=false` | `minmax(15rem, 18rem) minmax(34rem, 1fr) 6px var(--compare-width)` | 左目录/笔记、中正文、右原 PDF 三栏并存 |
| **`modal`**（窄屏弹层） | `compareOpen=true` 且 `W < 59rem`（或初始 `< 60rem`） | `W >= 60rem` | 维持默认单列布局 | 沿用 `<dialog class="rail-drawer">`；对照查看器迁入 `<dialog id="original-dialog">` |

- **严格同步更新顺序**：
  1. 变更前调用 `preserveReadingPosition()` 捕获文本锚点（见 §4.2）；
  2. 写入 `shell.dataset.layout` 与 `--compare-width`；
  3. 同步调用 `toc.setLayout({ layout, railDocked })`（`closed` 态下由 `reader_toc` 重新执行一次 `resize()`；非 `closed` 态下 `reader_toc` 直接服从 `railDocked`，不再自算 `article.left`）；
  4. 同步调用 `compare.setLayout({ layout })`（处理 `shell` ↔ `<dialog>` 迁移并恢复视口快照）；
  5. 同步执行阅读位补偿；
  6. 派发一次 `document.dispatchEvent(new CustomEvent("readweb:layout"))`，通知覆盖层重绘（彻底修复 1440px 下 `<article>` 仅水平平移时 `#note-overlay` 残留旧坐标的问题）。
- `#rail-toggle` 在 `triple` 态下转交布局控制器翻转 `dockOpen`，不再私自修改 `rail.hidden`。
- **首帧无跳变持久化**：`localStorage["readweb-compare-open"]` 与 `localStorage["readweb-compare-ratio"]` 按设备持久化；在 `chapter.html` `<head>` 放一段极简同步内联脚本预写初始标记，避免 ES Module `defer` 加载导致首帧从单栏闪跳双栏。

### 4.2 文本点阅读位锚定（解决 P0-2）

鉴于 `style.css:202` 禁用了 `overflow-anchor: none`，且切换分栏或拖拽分隔条会使当前段落自身折行变高，“记录块 `top` 差值”会在长段落中部产生几十到数百像素跳行。统一封装 `preserveReadingPosition(mutateLayout)`：

1. **捕获（只读、零 DOM 侵入）**：在焦点线 `focalY`（与 §6.2 统一常量 `FOCAL = 0.22`）处调用 `document.caretPositionFromPoint(articleCenterX, focalY)`（Safari 退化为 `caretRangeFromPoint`），构造折叠 `Range` 记录 `beforeTop = range.getBoundingClientRect().top`；若落在图片/占位上则退化为 `{ block, ratio }`。
2. **同步补偿（同一任务内，不等 rAF）**：执行 `mutateLayout()` → 同步读取 `range.getBoundingClientRect().top` → 立即 `window.scrollBy({ top: afterTop - beforeTop, behavior: "instant" })`。
3. **分隔条拖拽防累积漂移**：仅在 `pointerdown` 时捕获一次文本点 `Range`，整个拖拽过程的每次 rAF 复用同一 `Range` 计算补偿；拖拽限幅保证正文列 `>= 34rem`、PDF 列 `>= 22rem`，支持双击重置默认比例及键盘 `ArrowLeft`/`ArrowRight`（`role="separator"`）。

### 4.3 快捷核对与分栏对照统一入口 & 迁移状态快照（P1-7）

- **顶栏入口**：`.reader-controls` 新增 `#compare-toggle`（桌面文案「原页对照」，窄屏文案「原页」，经核算 390px 下顶栏总宽 ~264px，`output#current-page` 仍保留 ~110px 空间不溢出）；快捷键 `P`（受现有 `#rail-shortcut` 开关控制并避让输入态与 modal）。
- **既有触发点路由**（`.page-marker`、`核对原式`、`.notice` 按钮、笔记「原页」）：
  - 若当前处于 `dual`/`triple` 停靠态：直接在右侧分栏定位到对应页与 `bbox`，不弹模态窗；
  - 若当前处于 `closed` 态：打开 `<dialog id="original-dialog">` 做一瞥即关（`Esc`）核对，宽屏下弹层顶栏提供「固定到右侧对照」一键停靠。
- **DOM 迁移状态快照（P1-7）**：查看器内核在 `.reader-shell` 与 `#original-dialog` 之间迁移前，保存 `{ page, ny, zoom, fitMode }`，插回后在同一任务内测量 `--pdf-fit-width` 并按 `(page, ny)` 精确恢复滚动位置；`dialog.close()` 时必要时手动 `focus({ preventScroll: true })`，防止归还焦点引起正文跳滚。

---

## 5. PDF 连续虚拟页流、缩放与护眼体验

### 5.1 章节级虚拟化连续页流

- **元数据挂载位置（P2-4）**：将 `data-pages-root`、`data-start-page`、`data-end-page`、`data-page-sizes`、`data-page-labels` 挂在 `#pdf-compare` 上而非 `<article>`，保持 `<article>` 属性极简纯净。
- **零布局偏移（Zero CLS）**：按 `meta.pages[start-1:end]` 的 `(width_pt, height_pt)` 为章内每页生成 `<div class="pdf-page-stage" style="aspect-ratio: W / H">`；跨页段落与跨页图表在页面边界可连续上下对照。
- **窗口化 `<img>` 挂载**：以 `.pdf-viewport` 为 `root` 的 `IntersectionObserver`（`rootMargin: "120% 0px"`）仅挂载视口附近页面的 `<img>`；远离视口 `> 6` 页且非当前高亮页的主动卸载，大章内存可控且快速滑过时自动中止未完成请求。
- **跨章页兜底**：全书笔记中点击非本章页码的「核对原页」时，在 `#original-dialog` 以单页模式展示，不破坏本章连续页流。

### 5.2 缩放与滚动隔离（P1-5 / P1-6 / P1-8）

- **布局宽缩放（禁止 `transform: scale`）**：设置 `.pdf-page-stage` 宽度为 `calc(var(--pdf-fit-width) * var(--pdf-zoom))`，百分比 `.pdf-bbox` 与点击坐标换算在 `0.5×`–`3.0×` 全区间天然精确。
- **Phase 1 缩放手势收敛（P2-3）**：提供 `适应宽度`（默认）、`适应整页`、`− / +` 步进与 `Ctrl/⌘ + Wheel`（窄屏/触屏直接走系统双指缩放，`hq` 选档自动计入 `visualViewport.scale`；按住拖拽平移与双击缩放延至 Phase 2 以避免事件与触屏冲突）。
- **`(page, ny)` 缩放锚定（P1-8）**：由于页间存在固定间距与页码眉题，禁止用整体 `scrollTop * ratio` 换算；`Ctrl/⌘ + Wheel` 与分隔条拖拽触发的适应宽度重排均按光标/视口中心所在 `(page, ny)` 恢复：`scrollTop = stage.offsetTop + ny * stage.offsetHeight - cursorOffset`。
- **滚动隔离与事件防冒泡（P1-5 / P1-6）**：
  - `.pdf-viewport` 必须设置 `overscroll-behavior: contain`，防止滑到章首/章尾时链式带动正文滚动；
  - `reader.js:327` 与 `reader_annotations.mjs:817` 的 `window` 级 `wheel`/`touchmove` 监听显式忽略 `event.target.closest("#pdf-compare, #original-dialog")`，防止在 PDF 栏滚轮时推迟 SSE 解锁或取消 `#ann-` 深链聚焦。
- **两档护眼外观（P2-2）**：保留 `原色` / `夜间反相`（`invert(0.92) hue-rotate(180deg) brightness(0.92)`），且 **`filter` 仅作用于 `<img>` 元素本身**（不作用于 `.pdf-page-stage` 或 `.pdf-overlay`），保证强调高亮框始终清晰保真；浅色/深色主题分别记住偏好。
- **窄屏弹层工具栏收敛（P2-9）**：窄屏 `<dialog>` 仅在顶栏保留 `− / +`、页码、关闭，其余控件收进紧凑溢出菜单。

---

## 6. 数据模型补齐与双向联动状态机

### 6.1 服务端数据补齐（跨页缝合段 + `ListItem.bbox`）

1. **跨页缝合 `<p>` 续页坐标（P2-6 简化版）**：
   - 现状：[render.py:373-394](../src/readweb/renderer/render.py#L373-L394) 渲染缝合段落时仅传 `blocks[0]`。
   - 改动：在缝合段落的内嵌续页 `.page-marker` 上直接输出服务端静态属性 `data-next-bbox="x0,y0,x1,y1"`（无需自写多页复合字符串解析器，且与续页锚点天然相邻；同步更新 `tests/fixtures/article.html` 与契约测试）。
2. **`ListItem.bbox` 与 `normalize.VERSION = "10"`（采纳 P0-5 选项 A）**：
   - 现状：[normalize.py:780-796](../src/readweb/pipeline/normalize.py#L780-L796) 将连续 `LIST_ITEM` / `REFERENCE` / `DOCUMENT_INDEX` 合并为同一 `ListBlock` 时未保留后续条目的 `bbox`，导致参考文献整页（甚至跨双栏）只剩第 1 条的 `bbox`。
   - 改动：
     - `models.py`：`ListItem` 增加可选字段 `bbox: BBox | None = None`（兼容旧反序列化）；
     - `normalize.py`：构造每个 `ListItem` 时写入 `bbox=b.bbox`，`VERSION` 从 `"9"` 升至 `"10"`（依赖已有 `raw/` 分层缓存，由调度器毫秒级重算，**不重跑 OCR 或付费 API**；一次性迁移表现见 §2.3）；
     - `blocks.html`：`<li>` 在 `i.bbox` 存在时输出服务端静态 `data-bbox="x0,y0,x1,y1"`（`<li>` 不匹配 `article > [id][data-page]`，对 `reader_annotations.mjs` 零影响）。
   - **审计功能延至 Phase 2（P0-5）**：放弃基于“未覆盖面积”的启发式虚线框审计，待 Phase 2 直接利用服务端 `normalize.py:888-905` 已计算的缺失文本定位做精准漏识标注。

### 6.2 空间索引与非对称智能同步（解决 P0-4 / P1-10 / P1-11 / P1-12）

- **前端空间索引**：按物理页分桶 `Map<page, RegionEntry[]>`，在初始化与 `readweb:unlocked` 时重建：
  - 扫描 `article > [id][data-page]` 且严格过滤 `!el.closest(EXCLUDED_SELECTOR)`（排除翻译克隆节点与 `.notice`/`.slice-placeholder`）；
  - 对 `<ul/ol>` 若其直系/嵌套 `<li>` 带有 `data-bbox`，逐项索引（使参考文献与习题列表每条均可精准双向命中）；
  - 对跨页缝合 `<p>`，读取其主 `data-bbox` 以及内嵌 `.page-marker[data-next-bbox]` 展开各页片段。
- **统一焦点常量与粘滞目标（P0-4）**：
  - 定义唯一焦点线常量：`FOCAL = 0.22`，`focalY = barBottom + (innerHeight - barBottom) * FOCAL`。
  - **正向跟随（Web 滚动 → PDF）**：
    - 复用 `reader.js` 现有 rAF 滚动回调，取 `focalY` 命中的正文块（或其内的 `<li>`）；
    - 若存在 `stickyBlock`（由反向跳转设置）且 `focalY` 仍落在 `stickyBlock` 垂直范围内，保持目标不变；仅当用户主动滚离该块后清除 `stickyBlock` 并恢复常规采样；
    - **块内比例映射（P1-10）**：计算块内阅读进度 `t = clamp((focalY - blockTop) / blockHeight)`，映射到 `targetY = y0 + t * (y1 - y0)`（跨页缝合 `<p>` 按内嵌 `.page-marker` 所在 y 拆段分别映射；Chrome 整页翻译态 `.translated-ltr/.translated-rtl` 下因语序可能重排内嵌 marker，安全退化为按块首页映射）；
    - 仅当 `targetY` 落出 PDF 视口中间 `60%` 安全区或页码切换时温和滚动居中，杜绝放大长块时的微颤。
  - **手动浏览保护与静置恢复（P2-11）**：
    - 用户在 PDF 视口主动滚动/翻页离开当前阅读页后，暂停自动跟随并在 PDF 工具栏展示提示条：`已手动浏览第 M 页 · [回到当前第 N 页]`；
    - 点击「回到当前页」、执行显式定位、或「PDF 栏静置 `>= 8s` 且正文翻到新页」时自动恢复跟随。
- **显式定位入口（Web → PDF，彻底解决 P0-3 / P1-9 / P2-13）**：
  - **取消普通单击定位**，收敛为四类零冲突途径：
    1. **`Alt / Option + Click`**（`event.altKey && event.detail === 1`，排除 `a, button, [data-source]`，无 250ms 延迟，不与双击查词冲突；须在 macOS Safari 验收排除链接不触发下载）；
    2. **划词工具条 `#note-tools` 与编辑卡 `#note-editor` 新增「原页」按钮**：同步修复 [reader_annotations.mjs:525-537](../src/readweb/renderer/static/reader_annotations.mjs#L525-L537) 的点击委托，仅对 `[data-color], #add-note` 触发创建高亮；且「原页」作为只读动作**在译文选区/翻译态下同样开放**（映射至 `closest("article > [id][data-page]")` 的原始块，解决“看不懂译文想查原文”最高频场景）；
    3. **键盘快捷键 `Shift + P`**（定位当前焦点块，受快捷键偏好开关控制）；
    4. **既有入口统一接入**：`.page-marker`、`核对原式`、`.notice` 按钮、笔记列表每条均提供「原页」按钮。
- **反向点击定位（PDF → Web，解决 P1-11 / P1-12）**：
  1. 精确命中同页 `bbox`（重叠取面积最小）→ 容差近邻 `<= 0.03`；命中后将目标块（或续段内 `#page-P`）滚至 `focalY - 8px`（确保 `focalY` 落入目标块内）并设 `stickyBlock = target`；
  2. **部分解锁页扣留段（P1-11）**：若页 `P` 存在 `data-pages` 包含 `P` 的 `section[data-slot]` 且点击点未命中已解锁块，滚至该占位（若占位内扣留裁图有 `data-bbox` 则优先精确命中）并提示「该段等待相邻页解析」；
  3. **整页未解析 / 失败页**：按 `ny` 比例滚至 `#page-P` 占位处，自然触发 `reader.js` 游标调度将页 `P` 排入 P0；
  4. **共享边界页跨章直达（P1-12）**：若页 `P` 为本章首/末共享边界页且点击点未命中本章块，提示「该区域可能属于相邻章节，[前往对应章节]」，链接直接指向既有路由 `/read/{doc_id}/@p{P}?y={ny}`（复用 [flow.py:113-138](../src/readweb/renderer/flow.py#L113-L138) 的 `y` 归属判定）；
  5. **零 DOM 侵入视觉强调（P2-5）**：与 `#note-overlay` **合并同一套覆盖层宿主与重绘管线**（统一监听 `ResizeObserver`、`readweb:layout`、`readweb:unlocked`）。文本块强调直接复用已有 `rw-flash` Highlight（1.8s 淡出），图/表/公式/占位等非纯文本块在覆盖层绘制柔和强调框，全程 `<article>` `MutationObserver` 计数严格为 **0**。

---

## 7. 实施拆分、验收标准与文档同步清单

| 阶段 | 范围与涉及文件 | 核心验收标准 |
|---|---|---|
| **Phase 1a：后端分级与布局骨架** | • `adapter.py` / `web.py`：`?tier=std\|med\|hq&r=1`，独立 `hq_render_limiter(2)`，编码前二次断连与墓碑校验，无内存 LRU；<br>• `reader_layout.mjs`（新增）：单一所有者布局控制器、`scrollbar-gutter: stable`、四态滞回、`preserveReadingPosition()` 文本点同步锚定；<br>• `reader_toc.mjs`：接入布局控制器；<br>• `chapter.html` / `style.css`：`#compare-toggle`、`#compare-splitter`、`#pdf-compare`（元数据挂此）、`<head>` 首帧恢复脚本、`.pdf-viewport` `overscroll-behavior: contain`；<br>• `reader.js` / `reader_annotations.mjs`：过滤对照栏内 `wheel`/`touchmove` 冒泡、`#note-overlay` 监听 `readweb:layout`；<br>• `reader_compare.mjs`（新增骨架）：虚拟化连续页流、DPR 一次选档、`(page, ny)` 缩放锚定、两档护眼、DOM 迁移状态快照。 | 1. 后端单测：非法 `tier` 返 `422`；墓碑态 `med`/`hq` 返 `404` 不落盘；并发 `hq` 不阻塞 `std`；断连跳过编码；<br>2. 经典滚动条下在 `1520–1536px` 开关抽屉不振荡、不自关；<br>3. 长段落中部开关对照与拖拽分隔条，阅读位漂移 `< 2px`；<br>4. 390px 顶栏 `scrollWidth <= innerWidth` 且当前页可读；关闭态既有 `reader_toc_browser.py` 与 `track_a_browser.mjs` 100% 原样通过；<br>5. PDF 栏持续滚轮期间 `#ann-` 深链仍正常聚焦、SSE 解锁不被推迟；<br>6. 1440px 开关对照与拖拽后 `#note-overlay` 圆点与正文边缘误差 `< 1px`。 |
| **Phase 1b：双向联动与列表补齐** | • `models.py` / `normalize.py` / `blocks.html` / `render.py`：`ListItem.bbox` + `VERSION="10"` + `<li data-bbox>`；缝合段内嵌 `.page-marker` 输出 `data-next-bbox`；更新 `tests/fixtures/article.html`；<br>• `reader_compare.mjs`：空间索引（含列表项与缝合段）、统一 `FOCAL=0.22` + `stickyBlock` + 块内比例跟随、手动浏览暂停与 8s 静置新页恢复、反向点击（含扣留段与共享页 `@pN?y=` 跨章直达）、`Alt+Click` / `Shift+P`；<br>• `reader_annotations.mjs`：修复 `#note-tools` 委托防误建高亮，译文选区开放「原页」，合并覆盖层与 `rw-flash`。 | 1. 全交互链路 `<article>` `MutationObserver`（含属性）计数严格为 **0**（复用 `reader_annotations_browser.py:52` 探针）；<br>2. 反向点击跳至目标块后轻滚正文不回跳上一块；<br>3. 合成双栏 PDF 与参考文献列表页逐条双向命中；跨页缝合段两页均可双向命中；<br>4. 点击 `#note-tools`「原页」不创建高亮，译文选区可定位原页；<br>5. 共享边界页点击相邻章区域弹出 `@pN?y=` 直达链接；扣留段点击正确跳至占位；<br>6. 新增 `tests/reader_compare_browser.py`（Chromium / Firefox / WebKit 三引擎契约验收）。 |
| **Phase 2（后续迭代）** | 基于服务端 `positioned_words`/`missing_run` 的精准漏识标注覆盖层；PDF 拖拽平移与桌面双击缩放；双栏态非模态 `popover` 目录抽屉；PDF 栏快捷「换引擎重解析本页」入口。 | 漏识标注在参考文献与图内文字页零误报 |

**Phase 1 验收记录（2026-12-22）**

- 已同步 [设计纲领](design.md) §2.5 和 [技术规范](tech-spec.md) §2.1。运行 `uv run --with playwright==1.66.0 python tests/reader_compare_browser.py chromium firefox webkit` 可复现对照契约。目录、标注、对照三个套件均已通过三个引擎，关闭态 Track A 离线回放通过。
- 对照交互引起的正文 DOM 变更为 0。独立的渐进解锁场景核对服务端指定的占位替换，并在解锁后重新验证定位。Firefox 在原页边缘仍会传递滚轮事件，因此除 CSS 隔离外，在首尾边界拦截继续向外滚动的滚轮事件。
- 译文测试使用模拟扩展节点和整页翻译标记。Playwright WebKit 已验证 Option 点击链接时阅读器不接管事件。本机 Safari 未启用远程自动化，原生 Safari 下载行为尚未实测。

---

## 8. 独立评审结论与修订对照

本方案 v1 草稿由 **Claude Opus 5.5（High）** 基于全量源码只读审计与本机渲染基准完成独立评审，裁决为 **「有条件通过（5 项 P0 / 12 项 P1 / 14 项 P2）」**。v2 已逐条落实全部 P0、全部 P1 及核心 P2 建议：

| 评审项 | 评审发现的核心盲区 | v2 修订落实 |
|---|---|---|
| **P0-1 布局缺少单一所有者** | 开关对照时 `reader_toc` 的 `ResizeObserver` 不触发；`dockOpen` 与三栏形态循环依赖；经典滚动条下 `overflow:hidden` 致抽屉一开即关 | 引入 `reader_layout.mjs` 单一所有者；全局 `scrollbar-gutter: stable`；进入/退出阈值加 `1rem` 滞回（§4.1） |
| **P0-2 块 top 补偿重排失效** | `article` 禁用了 `overflow-anchor` 且折行改变块自身高度；等 rAF 补偿会闪一帧错位 | 改用 `caretPositionFromPoint` 文本点折叠 `Range` + 同任务同步补偿；拖拽全程复用首次捕获的 `Range`（§4.2） |
| **P0-3 单击定位事件冲突** | 与高亮 250ms 单击、`popover="auto"` 轻关闭、取消选区及触屏点按无仲裁，误触频发 | 取消普通单击定位；收敛为 `Alt+Click`、划词工具条「原页」、`Shift+P` 及既有入口（§6.2） |
| **P0-4 焦点线与落点不一致** | 采样 `22%` 而落点 `25%`，反向跳转 650ms 后一滚即回跳上一块 | 统一常量 `FOCAL=0.22`，落点 `focalY - 8px`，以 `stickyBlock` 取代 650ms 魔数（§6.2） |
| **P0-5 `ListBlock` bbox 与审计误报** | 整页参考文献常为单个 `ListBlock` 仅覆盖首条，启发式审计会大面积误报漏识 | Phase 1b 补齐 `ListItem.bbox`（`VERSION="10"` + `<li data-bbox>`）；审计延至 Phase 2 改用服务端缺失片段（§6.1） |
| **P1-1 / P1-4 DPR 选档与版本化** | Retina 屏适应宽度即超 `std`，先 std 再 hq 导致双倍渲染；`immutable` URL 缺版本号 | 按 `CSS 宽 × DPR × visualViewport.scale` 首次直选 `std`/`med(2.6)`/`hq(3.5)`，URL 带 `&r=1`（§3.2） |
| **P1-2 / P1-3 去 LRU 与独立限流** | 内存 LRU 引入删书 TOCTOU 竞态；与 `std` 共用 `CapacityLimiter(4)` 会阻塞占位图 | 去掉内存 LRU 改靠 HTTP `immutable` 缓存；`med`/`hq` 独立 `CapacityLimiter(2)` 并在编码前二次断连检查（§3.2） |
| **P1-5 / P1-6 滚轮冒泡与滚动链** | PDF 栏 `wheel`/`touchmove` 冒泡推迟 SSE 解锁、取消 `#ann-` 聚焦；滚到头带动正文 | `.pdf-viewport` 加 `overscroll-behavior: contain`；`reader.js` 与 `reader_annotations.mjs` 过滤对照栏事件（§5.2） |
| **P1-7 / P1-8 迁移丢滚动与缩放漂移** | DOM 在 shell/`<dialog>` 间迁移归零滚动；整体比例缩放因页间距在百页章漂移 | 迁移前后保存/恢复 `{page, ny, zoom, fitMode}`；缩放锚定统一用 `(page, ny)`（§4.3 / §5.2） |
| **P1-9 划词工具条误建高亮** | `#note-tools` 点击委托对任意 `button` 创建黄色高亮 | 委托收窄至 `[data-color], #add-note`，「原页」独立绑定且对译文选区开放（§6.2） |
| **P1-10 长块跟随微颤** | 放大后高块超出 60% 安全区导致中心点反复出入抖动 | 改用块内阅读进度比例 `t` 映射 `y0 + t*(y1-y0)`（§6.2） |
| **P1-11 / P1-12 扣留段与共享页死路** | 部分解锁扣留段被误判为无对应块；共享页相邻章区域只提示不跳转 | 扣留段滚至对应 `section[data-slot]` 提示等待相邻页；共享页提供 `/read/{doc}/@pN?y=` 直达链接（§6.2） |
| **P2 简化采纳** | 静态快照无生产入口；三档护眼冗余；`<article>` 属性与两套覆盖层可精简 | 仅工作台启用；护眼收敛为「原色/夜间反相」仅滤 `<img>`；元数据挂 `#pdf-compare`；合并覆盖层并复用 `rw-flash`；续页坐标改用 `.page-marker[data-next-bbox]`；新增 8s 静置新页恢复与 `<head>` 首帧状态恢复 |
