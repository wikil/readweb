# ReadWeb 阅读体验升级方案：悬浮目录与高亮笔记

> **状态**：已完成（v2.1，2026-12-16；带明示外部设备边界）。Stage 0 五项 Spike 与双层重锚扩样（659/660 = 99.85%、0 误挂）、Phase 1（悬浮目录与吸顶导航）与 Phase 2（零侵入高亮与开放笔记）均已完成实施，并通过两轮独立只读审核（Gate #1 PASS / Gate #2 PASS）及 Chromium 159 / Firefox 162 / WebKit 27.2 三引擎契约验收。明示外部设备边界：因本机 macOS Safari 未开启远程自动化且 iPhone 离线，macOS / iOS Safari 真机 MathML 覆盖层对齐与触屏工具条避让待发布前真机人工复核。v3 本地模型部署与多格式适配顺延。

所属纲领：[docs/design.md](design.md) ｜ 技术规范：[docs/tech-spec.md](tech-spec.md) ｜ 前置基线：[docs/v2-plan.md](v2-plan.md) · [docs/multi-engine-ocr-plan.md](multi-engine-ocr-plan.md)

---

## 1. 背景、定位与纲领对齐

### 1.1 阶段优先级调整

v2 与多引擎远程 OCR（OXR + DeepSeek OCR）已跑通「导入即读 → 游标调度 → 跨页缝合 → SSE 实时解锁」的核心管线。真实阅读使用中暴露出两个高频体验短板：

1. **缺乏悬浮目录与便捷跳转**：当前目录（`chapter.html` 的 `<nav class="contents"><details>`）静态位于正文顶部，下滑后即消失；全书章节与本章标题混排在一个无层级扁平列表中；SSE 渐进解锁出的新标题不会同步到目录；顶部控制栏（`.reader-controls`）与状态通知条（`#reader-notice`）也会随页面滚走。
2. **缺乏高亮与笔记能力**：长篇教材与论文精读离不开划线标重点与随手记批注，目前无法在阅读页直接划线、写笔记或导出读书摘录。

本方案将 v3 的本地 `Docling` 权重部署与多格式（EPUB/HTML/DOCX）适配器延后，优先打磨阅读工作台的 **导航体验** 与 **批注体验**。

### 1.2 与顶层纲领的对齐与修订范围

为什么原生高亮笔记在 ReadWeb 中合理（第一性原理理由）：
- **只有 ReadWeb 自身理解物理页 / 印刷页映射、SSE 渐进解锁、跨页缝合段、跨引擎重解析与孤儿态**，第三方通用网页批注扩展无法原生感知这些状态，也不支持“未解锁页点击笔记 → 自动触发 P0 解析并点亮”与“核对原页”。
- **不封闭、不排斥外部插件**：继续保留 `dc.identifier` 等已有 Hypothesis 兼容契约（两条路并存）；原生笔记层采用**本地开放格式（W3C TextQuoteSelector 风格 JSON + 标准 Markdown 含 LaTeX 导出）**，数据完全归用户所有；严守 `<article>` 零 DOM 侵入红线，不干扰沉浸式翻译与划词词典。

**定稿同步修订清单**（实施前随方案定稿一并更新）：
- [docs/design.md](design.md)：§1.1 第 4 条、§1.3 非目标、§3 路线图（v2.x 体验增强，v3 顺延）；
- [AGENTS.md](../AGENTS.md)：核心设计准则第 3 条（明示“不自建封闭笔记系统”，允许本地开放格式、零 DOM 侵入的轻量高亮与笔记）。

---

## 2. 模块一：悬浮目录与吸顶导航（Floating TOC & Unified Side Rail）

### 2.1 现有实现瓶颈核查

对照 [chapter.html](../src/readweb/renderer/templates/chapter.html)、[render.py](../src/readweb/renderer/render.py)、[flow.py](../src/readweb/renderer/flow.py) 与 [style.css](../src/readweb/renderer/static/style.css)：
1. **滚动丢失**：`<nav class="contents">`、`.reader-controls`、`#reader-notice` 均在常规流顶部，下滑后即消失（读到章节深处甚至看不到「解析结果已更新，点击刷新」通知）。
2. **语义污染正文容器**：`<nav class="contents">` 当前位于 `<main>` 内部（`chapter.html:21`），若填入完整全书书签树，Readability 类 AI 伴读扩展与页内搜索会把大量目录链接误判为正文。
3. **结构扁平且顺序有缺陷**：`render.py:324-340` 丢弃了层级信息，且把未匹配目录的标题统统追加在列表末尾（未按页序排列）。
4. **与渐进解锁脱节 & 锚点修正不全**：SSE 解锁出的标题不会同步到目录；`reader.js` 的 `correctFragment()` 目前仅修正 `#page-\d+`，未覆盖块级标题 `#p\d+-b\d+` 被翻译扩展克隆 ID 的情况。

### 2.2 布局与响应式架构（单侧栏双 Tab + CSS Grid，告别硬编码断点）

> **说明**：本节描述的双层顶栏与早期控件布局已被 [docs/ui-ux-redesign-plan.md](ui-ux-redesign-plan.md) 中的单层吸顶顶栏（含 2px 进度线、状态胶囊、`Aa` 外观面板与 `[⋯]` 任务菜单）及章末上下章导航取代，仅供历史溯源。

采纳独立评审意见，放弃复杂的“左目录 + 正文 + 右笔记”三栏互斥方案，收敛为**单一左侧悬浮面板（顶部 Tab 切换「目录 | 笔记」）**，大幅降低状态机复杂度并彻底消除 `1280–1440px` 笔记本屏幕在 Windows Georgia 字体下的挤压撞车问题：

1. **统一吸顶顶栏（Sticky Header Controls）**
   - 将 `.reader-controls` 与 `#reader-notice` 收纳进同一 `position: sticky; top: 0; z-index: 20` 容器（`class="reader-bar notranslate" translate="no"`），位于 `<main>` 之外。
   - 控件：`[侧栏开关（目录/笔记）]` · `[当前页码]` · `[跳页]` · `[解析选项]` · `[引擎设置]`；其下方紧贴 `#reader-notice`（隐藏时不占高度），确保重解析提示在任意滚动位置可见。
   - 标题（`h1–h6`）与页码锚点（`[id^="page-"]`）设置 `scroll-margin-top: 3.75rem`。
2. **Grid + Sticky 响应式侧栏（零硬编码视口像素断点）**
   - 将阅读区容器布局升级为：
     ```css
     .reader-shell {
       display: grid;
       grid-template-columns: 1fr min(66ch, calc(100% - 3rem)) 1fr;
       align-items: start;
     }
     ```
   - `<main>`（含 `.chapter-heading` 与 `<article>`）固定处于**第 2 列**（居中 `66ch` 版心不受影响），侧栏 `<aside class="reader-rail" translate="no">` 位于 `<main>` 之外（DOM 顺序在 `<main>` 前或后，视觉通过 Grid 放在第 1 列），内部设 `position: sticky; top: 3.75rem; max-height: calc(100vh - 4.5rem); overflow-y: auto`。
   - **自适应模式切换**：通过 `ResizeObserver` 检查实际左侧可用列宽（取正文与 `.reader-shell` 左边界之差，达到根字号的 15 倍即 `15rem` 时停靠，避免依赖 `offsetParent`）：
     - **宽屏停靠模式**：左侧栏直接停靠在第 1 列，不遮挡正文，支持一键收起/展开（状态存于 `localStorage["readweb-rail-open"]`）；
     - **窄屏 / 移动端抽屉模式**：使用原生 **`<dialog class="rail-drawer">`**（自带焦点陷阱、`Esc` 关闭与 `::backdrop` 遮罩，契合 `tech-spec.md` §2.1.2），点击目录项后自动关闭。
   - **同步更新既有浏览器测试**：更新 `tests/track_a_browser.mjs:276-282`（原断言 `.chapter-heading` / `.contents` / `article` 在 640px/390px 下左右边缘一致），改为断言「窄屏抽屉关闭时不占文档流，`.chapter-heading` 与 `article` 边缘对齐」。

### 2.3 目录结构、层级口径与跨章直达

在左侧栏的「目录」Tab 下，提供「本章大纲 / 全书目录」子切换（短文档仅一章时隐藏「全书目录」）：

1. **本章大纲（避免两套层级刻度混排）**
   - **有章内书签时**（`meta.toc` 落在本章范围内的条目数 `>= 2`）：大纲以 `meta.toc` 书签树为准，保持单一且稳定的层级缩进（归一化 `level`）；服务端 `item_renderer` 在渲染 `HeadingBlock` 时，若该标题匹配某条 `meta.toc` 记录，**直接输出渲染期属性 `data-toc="<entry_idx>"`**（SSR 与 SSE 共用同一 `item_renderer`，严格维持终态同构，前端无需复制 Python 的 `heading_matches` 算法！）。当对应标题解锁进入 DOM，前端仅凭 `data-toc` 即把该书签的 `href` 从 `#page-N` 升级为精确 `#<heading.id>`。
   - **无章内书签时**（无 TOC 或仅 1 条章标题书签）：大纲由已解析的 `<article>` 标题（扫描 `h1–h6`，严格过滤翻译扩展节点）按文档序自动构建，按章内最小标题级归一化缩进；首屏尚无标题时轻提示「随阅读解析自动生成大纲」。
   - 修复现有 `render.py:340` 导航顺序缺陷：未匹配标题严格按 `(page, DOM 顺序)` 排序，不再统统追加在列表末尾。
2. **全书目录（服务端按树归属算章，禁止走 `@p` 裁决）**
   - 评审揪出关键 Bug：`flow.py:126-127` 中 `resolve_page_chapter` 在共享页无 `y` 时默认返回后一章（`visible[-1]`），因此跨章链接若走 `/read/<doc>/@p<n>`，会把共享页上半段的上一章小节错误跳进下一章。
   - **修正方案**：服务端遍历 `meta.toc` 书签树时，按树层级（顶级或已下钻一级对应的 `Chapter` 归属）直接为每个条目计算其真实所属 `chapter.slug`，生成精确链接 `/read/<doc_id>/<chapter.slug>#page-<n>`（共享页两章均有 `#page-<n>` 锚点）。按顶级根切分冻结章节序列，子项只能认领本根区间内的提升章。全书目录按最小书签层级归一化缩进，缺失前置页时在开头补入口，保留原书签索引。当 `meta.toc` 为空时展示 `meta.chapters`。
   - **防正文污染**：全书书签树 HTML 置于 `<template id="book-toc-template">` 内，仅在用户切到「全书目录」Tab 时才实例化，避免数百条书签干扰页内搜索（`Cmd+F`）和外部伴读扩展。
3. **ScrollSpy、搜索与事件解耦**
   - 条目数 `> 12` 时展示本地关键词过滤框；
   - ScrollSpy 复用 `reader.js` 现有 `requestAnimationFrame` 滚动节流，更新目录项 `aria-current="location"`。比较条目和列表的可见边界，只调整列表 `scrollTop`，避免 Firefox 连带滚动正文。静态快照保留 `data-chapter`、片段修正与独立的轻量 rAF 滚动监听。
   - `reader.js` 在 `applyUnlocks()` 公共末尾路径（注意避开 `reconnect(0); break` 提前退出分支）统一派发 `document.dispatchEvent(new CustomEvent("readweb:unlocked", { detail: { pages } }))`，`reader_toc.mjs` 与 `reader_annotations.mjs` 通过事件解耦监听，不耦合 `reader.js` 内部闭包；
   - 扩展 `correctFragment()` 同时支持 `#page-\d+` 与 `#p\d+-b\d+`（过滤翻译扩展克隆节点）；
   - 保持现有 250ms 停留防抖不变（不新增 `sentPage` 分支复杂度）；快捷键用 `event.code` 判断（避开输入态与多语种布局问题，并可开关，避免与 Vimium 冲突）。

---

## 3. 模块二：零侵入高亮与开放笔记（Zero-Mutation Highlights & Open Notes）

### 3.1 渲染引擎：`CSS Custom Highlight API` + 全链路零 DOM 侵入

坚持使用原生 **`CSS.highlights` + `::highlight(...)`** 渲染高亮（零 `<mark>` 节点插入、不拆分 `TextNode`、不触发沉浸式翻译 `MutationObserver`、天然支持跨格式/跨行内公式/跨段落单 `Range`）。

针对独立评审揪出的 6 项 P0/P1 实战盲区，确立以下硬性工程契约：

1. **【P0-1 防护】严禁选区跨越未解析占位符**
   - 创建高亮前用 `range.intersectsNode(slot)` 检测选区是否与任何 `.slice-placeholder`（含 `[data-slot]` 与 `PageCard`）相交。
   - 若相交：拒绝创建并轻提示「选区包含未解析或无法结构化的页面，请待该页解析后分段划线」（或截断至占位符前侧），彻底杜绝 SSE `replaceWith` 解锁后活动 `Range` 悄悄吞并整页新正文。
2. **【P0-3 防护】行内/独立公式原子化（`U+FFFC` 占位符）**
   - `extractNormalizedStream()` 同步生成 §3.2 的流 A 和流 B。A 将 `.math-inline` 和 `.eq-body` 各记作一个 `U+FFFC`，吸收 MathML 与错误回退的渲染差异。B 保留 DOM 文字，处理同一符号在两次解析中分别被识别为公式和普通文本的情况。
   - 创建高亮时，若选区起点或终点落在 `[data-latex]` 内部，自动向外扩展覆盖整个公式外侧（与 `reader.js:399-408` 保持一致）。
   - `exact_latex` 仅用于侧栏展示与 Markdown 导出，**绝不参与锚定匹配**。
   - 抽离共享纯函数 `serializeRange(range, { latex: true })`，统一剥离翻译节点、`.notice`、`.page-marker`、`.slice-placeholder`、`.equation button`、`.eq-tag`，并覆盖 `h1–h6`，由 `copy` 处理器与高亮创建器共同调用。
3. **【P0-4 防护】外部扩展改写 DOM 时的只读监测与 `suspended` 态**
   - 当 `document.documentElement.matches(".translated-ltr, .translated-rtl")` 成立时，立即隐藏活动高亮并置为 `suspended`，停止重锚和孤儿判定。单独监听根元素的 class 变化以便恢复。禁止用 `querySelector("font")` 或 `p > font:only-child` 判断翻译态，双语扩展也会插入这些节点。
   - 对 `<article>` 仅作只读观察（`childList / characterData / subtree`）。节流后使受影响块的流缓存失效，再做四重校验。① Range 存在且未折叠。② 起点仍在正文。③ 终点仍在正文。④ 排除 `EXCLUDED_SELECTOR` 后，`extractNormalizedStream(range)` 按本次命中模式与 `exact` 或 `exact_text` 相等。禁止直接比较 `range.toString()`。
   - 任一项失效且没有整页翻译标记时，先在原块、原页的非译文流内按 §3.2 安全规则局部重锚。Hypothesis 拆分文本但原文仍在且定位唯一时，原地恢复 `active`。因外部改写导致原文消失或无法确定位置时保持 `suspended`，不要扩大到整章。关闭翻译或后续观察到原文恢复时重新验证，成功后再显示。
   - 外部改写期间不将高亮转为 `orphan`。`orphan` 和 `suspended` 都只存在于客户端，永不写回后端。
4. **【P0-5 防护】定位脉冲与 WebKit 公式绘制**
   - 常规背景与混合正文高亮使用 `CSS.highlights`，不为每个行内式额外绘框。普通定位脉冲使用临时 `rw-flash` 组，持续 1.8 秒后移除。
   - Spike #1 中 WebKit 的 MathML 背景和下划线纯色像素均为 0，矩形仍可用。在 WebKit / Safari 上，对去空白后仅含 `.math-inline`、`.eq-body` 的纯公式高亮，以及**所有含公式的 `rw-flash`**，按 `range.getClientRects()` 绘制半透明矩形。无 `CSS.highlights` 时也复用此层作定位反馈。
   - 绝对定位覆盖层独立挂在 `<body>` 下、`.reader-shell` 之外，按文档坐标绘制，不拦截指针。随 `ResizeObserver`、`readweb:unlocked` 和重锚更新位置，脉冲到期清除。禁止为此定位 `<main>` 或改动 `<article>` 内节点、属性及样式。交付前须在 macOS 和 iOS Safari 真机复核 MathML 绘制与覆盖层对齐。
5. **【P0-6 防护】精准命中测试与跨块索引**
   - 块索引严格限定顶层正文块 `article > [id][data-page]`（绝不使用会误命中 `.page-marker` 的 `[data-page][id]`）；每条高亮注册到其**相交的全部块**（支持跨段高亮命中）。
   - 点击命中测试：排除 `a, button, [data-source]`；仅处理 `event.detail === 1` 且延迟 `~250ms`（避免与双击查词冲突，若期间触发双击或选区非折叠则取消）；优先使用 `document.caretPositionFromPoint`（Safari 回退 `caretRangeFromPoint`）结合 `range.isPointInRange(node, offset)` 判定，并用 `getClientRects()` 复核排除行尾空白误触；重叠高亮优先命中范围更短者。
6. **【P1-6 / P1-13 防护】选区快照与扩展过滤清单**
   - 统一共享过滤选择器常量（放在 `reader_pages.mjs`）：`.notice`, `.slice-placeholder`, `.page-marker`, `.equation button`, `.eq-tag`, `[class*="immersive-translate-"]`, `[data-immersive-translate-translation-element-mark]`, `immersive-translate-target`。
   - 在防抖后的 `selectionchange` 回调立即 `cloneRange()`，工具条消费快照，无需 `pointerup`。桌面默认放在选区**上方偏左**，短选区的工具条右缘不越过选区右缘，位置限制在视口内，避开右上方的沙拉查词与右下方的沉浸式翻译图标和气泡。触屏暂放选区下方避让系统菜单，交付前须真机核验。工具条和编辑卡优先使用原生 `popover`。
   - 带笔记的高亮一律使用正文外页边提示点。放弃 `::highlight()` 的 `text-decoration`，避免与链接下划线冲突。

### 3.2 以引文与页内偏移为核心的弹性锚定模型

采纳评审 P0-2 核心判断：**跨页缝合会导致块 ID 随相邻页状态变化（如某页先失败后重试并入上页），因此锚定必须以「引文 + 页内偏移」为主，`block_id` 仅作候选提示。**

```python
AnnotationColor = Literal["yellow", "green", "blue", "pink"]

class QuoteSelector(BaseModel):
    exact: str = Field(min_length=1, max_length=10_000)         # 规范化匹配串（含 U+FFFC 公式占位）
    exact_text: str | None = None                              # 可省略的流 B 引文，兼容旧数据
    exact_latex: str = Field(min_length=1, max_length=20_000)   # 含 $...$/$$...$$ 供展示与导出
    prefix: str = Field(default="", max_length=128)             # 前 32 字符规范化上下文
    suffix: str = Field(default="", max_length=128)             # 后 32 字符规范化上下文

class TargetHint(BaseModel):
    page_offset: int | None = Field(default=None, ge=0)         # 自 page_start 页首（.page-marker）起的规范化字符偏移
    start_block_id: str | None = Field(default=None, max_length=64)  # 仅作第一候选加速提示

class Annotation(BaseModel):
    id: str                         # 服务端生成："ann_" + secrets.token_hex(6)
    anchor_version: str = "1"       # 规范化算法版本，便于未来迁移
    chapter_slug: str
    page_start: int = Field(ge=1)
    page_end: int = Field(ge=1)
    color: AnnotationColor = "yellow"
    quote: QuoteSelector
    target: TargetHint = Field(default_factory=TargetHint)
    note: str = Field(default="", max_length=20_000)
    rev: int = Field(default=1, ge=1)   # 单条修订号，用于 PATCH 乐观锁
    created_at: datetime                # 服务端生成
    updated_at: datetime                # 服务端生成

class AnnotationStore(BaseModel):
    schema_version: str = "1"
    annotations: list[Annotation] = []
```

#### 双层精确匹配（`anchor_version = "1"`）

首次 Spike #4 中，单独使用公式占位的召回为 91.5%，去公式周边空白后为 94%。相同的字母可能在一次 OCR 中是公式、另一次是纯文本。反过来，MathML 的符号渲染和 `math-error` 的字面源码也可能不同。创建时从同一个选区生成两种表示，使用共享排除清单，保留规范化字符与 DOM 边界的对应关系。

| 流 | 建立与用途 |
|---|---|
| A（`exact`） | 将每个行内式或独立式映射为一个 `U+FFFC`，去断行连字符 `-\s+`，将连续空白折为一个空格，将 `\s*\uFFFC\s*` 收为单个公式位，再将 `\s+([,.;:!?])` 替换为 `$1`。公式位只匹配公式位。 |
| B（`exact_text`） | 保留公式 DOM 的 `textContent`，同样去断行连字符、折叠空白、删除西文标点前的空白。缺少该字段的旧数据只走 A。 |

`prefix` 和 `suffix` 取流 A 选区两侧各最多 32 个规范化字符，`page_offset` 同样按 A 计。流 B 命中时通过对应的 DOM 边界映回 A 来比较上下文和偏移。`exact_latex` 只用于展示和导出，禁止作为搜索、校验或消歧输入。

1. **等待条件**。若目标页范围仍有 `section.slice-placeholder[data-slot]`，保持 `pending`。没有 `data-slot` 的终态 PageCard 不等待。按块缓存，收到 `readweb:unlocked` 后仅对涉及页面增量重试，耗时任务放入 `requestIdleCallback`。
2. **Tier 0 快速校验**。在 `start_block_id` 或同页 `page_offset` 附近先验证 A，再验证可用的 B。位置仅作候选提示，不能跳过下述防误挂规则，也不能用 B 覆盖 A 的歧义。
3. **Tier 1 公式原子流**。在章内 `[page_start - 1 .. page_end + 1]` 的已解析正文中精确查找 A，按下述规则选取唯一位置。
4. **Tier 2 规范文本流**。仅当 Tier 1 的精确候选数为零且 `exact_text` 有值时，才在同一窗口精确查找 B。A 有候选但拒挂时禁止用 B 绕过拒挂。两层都不使用编辑距离模糊匹配。
5. **终态**。目标页已终态且无安全匹配时进入 `orphan`，保留摘录、笔记、跳页与核对原页入口。外部改写按 §3.1 的 `suspended` 规则处理。

**防误挂红线（所有层级均须单测）**

- 有效字符只计字母、数字和汉字。若 `exact` 去除公式位及空白后有效长度小于 4（含纯公式和 1–3 字符），即使只有一个候选也必须验证上下文。至少一侧连续匹配的上下文须含 4 个有效字符，或在同页偏移容差内且上下文得分非零。禁止仅凭通配位、块 ID 或偏移盲挂。
- 上下文分取前文公共后缀与后文公共前缀的有效字符数之和。多候选仅接受正分且唯一最高者。最高分为零直接拒挂。正分平票仅允许同页 `page_offset` 在容差内唯一就近区分，否则拒挂。缺失偏移不得按零处理。本轮 Spike 使用 ±8 个流 A 字符作为实验容差。
- 复验须区分真实跨引擎与人工降级，覆盖 Attention、Swin 双栏多页、独立公式、`math-error`、重复短句、无有效上下文与页窗口消歧。**准入门槛为召回 ≥ 95% 且误挂为 0**。负例拒挂不计入召回分母，任何错误挂接均计误挂。
- 2026-12-16 扩样使用 Attention 第 4、6 页及 Swin 第 4 页真实配对，窗口相邻页保留 OXR。独立公式 18/18、跨段 42/42、段内引文 599/600，唯一漏召回是短符号在目标引擎中并入较长公式。另行统计的人工降级 242/242、消歧正例 30/30、拒挂负例 43/43 均符合预期。完整口径见本地 `local/experiments/2026-12-16_reading-experience-spike.md`。

### 3.3 交互细节与开放导出

1. **护眼双主题色板**（对齐 `docs/tech-spec.md` §3.3）：
   - 暖纸浅色：黄 `rgba(245, 200, 66, 0.36)` · 绿 `rgba(116, 184, 126, 0.32)` · 蓝 `rgba(108, 166, 224, 0.30)` · 粉 `rgba(224, 128, 148, 0.30)`；
   - 柔墨深色：黄 `rgba(218, 172, 48, 0.28)` · 绿 `rgba(88, 166, 108, 0.28)` · 蓝 `rgba(88, 148, 214, 0.28)` · 粉 `rgba(206, 104, 128, 0.28)`。
2. **侧栏「笔记」Tab**：
   - 支持「本章 / 全书」切换、颜色过滤、「仅看含笔记」开关、关键词搜索；
   - **排序**：已锚定条目在客户端按 `Range.compareBoundaryPoints` 精确排文档序，未锚定/跨章条目按 `(chapter_order, page_start, target.page_offset)` 排序；
   - **深链 `#ann-<id>` 时序**：若目标页未解锁，滚至 `#page-<page_start>` 触发解析；在 `readweb:unlocked` 与滚动补偿完成后自动聚焦该高亮；若等待期间用户手动滚动（`lastScroll` 更新），立即取消自动抢焦点；
   - **笔记编辑防抖**：自动保存防抖 `>= 800ms`（或显式 `Cmd/Ctrl+Enter` 保存），避免逐键落盘；
   - **多标签页同步**：通过 `BroadcastChannel("readweb-ann:" + docId)` 同步增删改，标签页切回前台（`visibilitychange`）时携带 `ETag` 增量校验刷新；
   - **删除书籍保护**：书架页删除带笔记的文档前，弹窗明示「该书包含 N 条高亮/笔记，删除后不可恢复」，并提供**一键先导出 Markdown** 入口。
3. **开放导出与跨机无损迁移（零锁定）**：
   - **单书 / 单章 Markdown 导出**：`GET /api/docs/{doc_id}/annotations/export?format=markdown&chapter=<slug>&include_links=true|false`。
     - 服务端单一路径生成，客户端「复制 Markdown」直接 `fetch` 同一接口，消除双份格式漂移；
     - 多行引文逐行加 `> ` 前缀，数学公式还原为 `$...$` / `$$...$$`；`include_links=true` 时基于请求 `origin` 生成绝对 URL（导入 Obsidian / Notion 后可直达点击），`include_links=false` 适合纯离线笔记库；`Content-Disposition` 严格使用 RFC 5987 `filename*=UTF-8''...` 编码防注入。
   - **单书开放 JSON 导出**：`GET /api/docs/{doc_id}/annotations/export?format=json&chapter=<slug>`。
     - 输出自描述结构（`schema_version`、`exported_at`、`doc_id`、`doc_sha256`、`doc_title`、`annotations`），既可被外部脚本/AI 处理，也可直接导入另一台 ReadWeb 实例原位恢复高亮。
   - **单书 JSON 幂等合并导入**：`POST /api/docs/{doc_id}/annotations/import`（侧栏「笔记」底部与书架提供入口）。
     - 校验导入文件中的 `doc_sha256` 是否与当前书一致：同哈希自动放行；若哈希不一致（例如换了重新压缩的同书 PDF），默认返回 `409 Conflict` 并告知差异，仅当显式传入 `allow_hash_mismatch=true`（前端二次确认）时放行，利用「引文 + 公式占位 + 页窗口」尽力重锚（无法对齐的进入 `orphan` 保留文字）；
     - 即使新旧机器使用不同 OCR 引擎（如 OXR 换 DeepSeek OCR），仍可通过引文弹性重锚点亮；
     - 按 `annotation.id` 幂等合并，支持 `conflict="skip" | "newer" | "overwrite"`（默认 `skip` 最安全），返回 `{imported, updated, skipped, conflicts}` 摘要；单条字段与整文件上限（`5,000` 条 / `8 MB`）沿用与 `POST` 相同的严格校验。
   - **全书架一键笔记备份包（`.zip`）**：`GET /api/annotations/export`（书架页提供入口）。
     - 仅打包全库有批注书籍的 `json/<doc_id>-<safe_title>.json`（无损恢复用）、`markdown/<doc_id>-<safe_title>.md`（直读或迁入 Obsidian 用）以及 `manifest.json`，**不含原 PDF 与可再生图片/OCR 缓存**，整包极轻，适合日常备份与整机迁移。

### 3.4 后端存储、API 与安全契约

1. **原子存储、墓碑锁顺序与演进边界**
   - 路径：`<root>/<doc_id>/annotations.json`；整文件大小硬上限 **`8 MB`**（单条上限 `50 KB`，单文档上限 `5,000` 条；单条 `POST`/`PATCH` 请求体 `<= 128 KB`，`import` 请求体 `<= 8 MB`）。
   - **轻量定位与演进拐点**：复用现有纯文件系统内容寻址架构，零数据库进程、明文透明、Pydantic v2 读写单书百 KB 仅 1–5ms，与可再生的 `pages/` 和 `engines/` 缓存天然分离（`annotations.json` 为唯一不可再生的用户核心资产）。待未来书库达到数百～上千本或引入“跨全书库全文/笔记检索”时，再叠加单文件 SQLite FTS5 作为派生索引，平滑演进且不破坏现有 JSON 真相源。
   - **删除竞态防复活**：由于 `atomic_target` 会执行 `mkdir(parents=True)`（`store.py:18`），全部写操作（含 `import`）的「检查 `doc_id not in scheduler.tombstones` 与 `meta.json` 存在 → 读 → 改 → 原子落盘替换」**整体置于 `scheduler.document_lock(doc_id)` 内**，确保删除书籍后绝不会因延迟写请求复活空目录及旧笔记（大文档若需减少持锁时长，可将 JSON 校验与序列化前置，锁内执行最终版本校验与写入）。
2. **REST API 与严格校验（复用 `auth.py` 鉴权与 CSRF 中间件）**
   - `GET /api/docs/{doc_id}/annotations?chapter=<slug>`：校验可选 `chapter` 合法性，返回列表、全书总数与 `ETag`；
   - `POST /api/docs/{doc_id}/annotations`（`201`）：服务端生成 `id / rev=1 / created_at / updated_at`；校验 `chapter_slug` 存在且 **`chapter.start_page <= page_start <= page_end <= chapter.end_page`**（不止于 `<= page_count`）；
   - `PATCH /api/docs/{doc_id}/annotations/{ann_id}`：`ann_id` 通过 `Path(pattern=r"^ann_[a-f0-9]{12}$")` 校验；字段白名单仅允许 `color`、`note`、**必填 `expected_rev`**（不匹配返回 `409 Conflict`），更新后 `rev += 1`；
   - `DELETE /api/docs/{doc_id}/annotations/{ann_id}`：按 ID 删除；
   - `GET /api/docs/{doc_id}/annotations/export?format=markdown|json&chapter=<slug>&include_links=true|false`：返回单书/单章 Markdown 或开放 JSON；
   - `POST /api/docs/{doc_id}/annotations/import`：校验 `doc_sha256`、逐条合法性与总量上限，执行幂等合并；
   - `GET /api/annotations/export`：返回全书架笔记备份 `.zip`（跳过墓碑态与无批注书籍，zip 内文件名做安全清洗防路径穿越）。
   - 前端渲染笔记正文一律走 `textContent`，**严禁 `innerHTML`**。

---

## 4. 模块划分与分阶段交付

前端按职责拆分为原生 ES Module（无构建链）：
- `src/readweb/renderer/static/reader_pages.mjs`：新增共享排除选择器常量与 `serializeRange()` 纯函数
- `src/readweb/renderer/static/reader_toc.mjs`：悬浮侧栏框架、目录视图（本章/全书）、`data-toc` 升级、SSE 同步、ScrollSpy、搜索过滤
- `src/readweb/renderer/static/reader_annotations.mjs`：规范化文本流（含公式 `U+FFFC` 原子化）、弹性锚定器、`CSS.highlights` 渲染与命中测试、只读 `MutationObserver` 与 `suspended` 态、划词工具条、编辑卡、笔记视图、`BroadcastChannel` 同步
- `src/readweb/core/annotations.py`：Pydantic 模型、`AnnotationStore` 读写、Markdown / JSON 导出、幂等导入合并与全库 `.zip` 打包器
- `src/readweb/app/web.py`：新增 7 个批注与迁移路由，并在书架页提供全库导出及删书前防丢提示

| 阶段 | 交付范围 | 验收关键点 |
|---|---|---|
| **Stage 0：最小 Spike 验证** | 完成第 6 节前 5 项浏览器与语料实测，沉淀至 `local/experiments/` | 拍板 `::highlight()` `text-decoration` 可用性、双层精确匹配跨引擎召回率（`>= 95%` 且零误挂）、词典插件弹窗位置 |
| **Phase 1：悬浮目录与吸顶导航** | 吸顶控制/通知栏、`<main>` 外单侧栏（Grid + Sticky / 窄屏 `<dialog>`）、服务端 `data-toc` 与按树归属的跨章链接、修复导航排序、`readweb:unlocked` 同步、ScrollSpy、更新 `track_a_browser.mjs` | 宽屏（1280/1440px）与窄屏（640/390px）零挤压；共享页跨章跳回正确章；无书签 PDF 随解锁自动生成大纲；翻译克隆标题不重复 |
| **Phase 2：零侵入高亮与开放笔记** | 后端 `annotations.json` + 7 API（含 JSON 导入导出与全库 `.zip` 备份）+ 书架删书防丢提示；前端 `CSS.highlights` + 弹性锚定 + 选区快照工具条 + 点击编辑卡 + 笔记 Tab + `#ann-<id>` 深链 | 全链路 `<article>` `MutationObserver`（含属性）计数为 **0**；跨占位选区不扩张；跨公式与跨页缝合段划线与导出无损；整页翻译进 `suspended` 不引发孤儿风暴；JSON 导出→重新导入幂等还原；并发/墓碑/权限/冲突单测全绿 |

---

## 5. Claude Opus 独立评审结论与修订对照

本方案 v1 草稿已由 **Claude Opus** 基于源码只读审计完成独立评审，总体裁决为 **「有条件通过（Phase 1 修掉 P1 可开工；Phase 2 须修掉 6 项 P0 并完成 Spike 后定稿）」**。v2 已逐条落实所有关键意见：

| 评审项 | 评审发现的核心盲区 | v2 修订落实 |
|---|---|---|
| **P0-1 跨占位选区扩张** | 活动 `Range` 跨越 `section[data-slot]` 时，SSE `replaceWith` 会让高亮悄悄吞并整页新正文 | 创建前 `intersectsNode(.slice-placeholder)` 拦截/截断，并补契约测试（§3.1.1） |
| **P0-2 块 ID 依赖缝合状态** | 跨页缝合段仅保留首块 ID，相邻页失败→重试会使块 ID 消失 | 改为**引文 + 页内偏移（自 `.page-marker` 起）**为主，`start_block_id` 仅作候选提示（§3.2） |
| **P0-3 公式文本流污染** | MathML `textContent` 与 `math-error` LaTeX 不一致，Safari 内部选区边界不稳 | `.math-inline`/`.eq-body` 统一原子化为 `U+FFFC` 占位符，选区落入公式内部自动外扩（§3.1.2） |
| **P0-4 外部改 DOM 与孤儿风暴** | Chrome 整页翻译 / Hypothesis 导致 Range 塌缩；按英文重锚中文页面会全章变 orphan | 挂只读 `MutationObserver` 监测 Range 失效；翻译态置 `suspended`；`orphan` 永不写回后端（§3.1.3） |
| **P0-5 脉冲定位违背零 DOM 侵入** | 给 `<p>` 加 class/style 做聚焦脉冲会触发 `MutationObserver` | 改为临时 `Highlight("rw-flash")` 1.8s 后清除；降级浏览器走 `<article>` 外覆盖框（§3.1.4） |
| **P0-6 命中选择器误中页码** | `closest("[data-page][id]")` 会命中 `.page-marker` 且漏跨块高亮 | 改为 `article > [id][data-page]` + 跨块全登记 + `caretPositionFromPoint` + rect 复核（§3.1.5） |
| **P1-1~P1-14 目录/交互/测试** | `@p` 共享页误跳下章、JS 重复写 `heading_matches`、`<nav>` 在 `<main>` 内、`PageCard` 误判 pending、1280px Georgia 撞车、iOS 选区与双击查词冲突、删书丢笔记等 | **全部采纳**：服务端按树算章、服务端出 `data-toc`、`<nav>` 移出 `<main>` + `<template>` 放全书树、`pending` 仅认 `[data-slot]`、Grid+Sticky 单侧栏、`selectionchange` 快照、单击 250ms 防双击冲突、删书前提示与导出（§2.2–§3.4） |
| **P2 降复杂度与细节补齐** | 砍掉三栏共存、静态快照验收、绕过 250ms 防抖、`kind="block"`、自研编辑距离模糊匹配；补 `expected_rev` 必填、`8MB` 上限、`BroadcastChannel`、绝对链接与 `filename*` 编码、`CustomEvent` 解耦 | **全部采纳**（仅对 P1-3 做了一处细化：当 `meta.toc` 在本章内仅 0–1 条即无章内子书签时，仍回退使用解析出的 `h1–h6` 生成本章大纲，避免仅章级书签的大书在本章内大纲空白） |

---

## 6. 实施前最小验证（Spike）与契约测试清单

### 6.1 实施前 Spike（实验记录沉淀至 `local/experiments/2026-12-xx_*.md`）

1. **`CSS.highlights` 跨浏览器绘制矩阵**：在 Chrome、Safari 17.2+、Firefox 140+ 实测跨 `latex2mathml` 行内公式、`.page-marker`、`<a>`、跨 `<p>`、表格单元格的 `::highlight()` 背景色与 `text-decoration` 绘制表现及 `getClientRects()` 精度。
2. **活动 `Range` 存活与 `suspended` 验证**：在沉浸式翻译（双语）、Chrome 整页翻译、Hypothesis 扩展三种场景下验证只读 `MutationObserver` 与 `suspended` 降级，避免孤儿风暴。
3. **跨占位选区扩张复现与拦截验证**：复现 P0-1 现象并验证 `intersectsNode` 拦截后解锁无扩张。
4. **跨引擎锚定语料评测**：在本地同一章的 OXR 与 DeepSeek OCR 缓存间随机抽样 200 条引文互相重锚，对比「公式原子化 `U+FFFC`」vs「原始 `textContent`」的召回率与误挂率，并按 §3.2 对双层策略扩样复验（门槛：**误挂 = 0，召回 >= 95%**）。
5. **命中测试与插件弹窗避让实测**：对比 `caretPositionFromPoint` + rect 方案与双击查词、链接/页码点击的交互；实测沙拉查词与沉浸式翻译划词图标位置确认工具条方位。

### 6.2 入库自动化契约测试（仅用 `tests/fixtures/` 合成夹具）

1. 侧栏与目录位于 `<main>` 外、带 `translate="no"`、全书树位于 `<template>` 中；SSR 与 SSE 终态同构（含 `data-toc`）。
2. 更新 `tests/track_a_browser.mjs` 移动端断言；验证翻译克隆标题不重复、ScrollSpy 准确、`#p\d+-b\d+` 片段修正生效。
3. 共享页上属于上一章的小节链接直达上一章（回归防护 P1-1）。
4. 高亮创建、改色、编辑、删除与 `rw-flash` 聚焦全程，`<article>` 上 `MutationObserver`（含 `attributes`）计数为 **0**。
5. `serializeRange()` 剥离翻译节点与 `.notice`，覆盖 `h1–h6`，行内/独立公式准确还原为 `$...$` / `$$...$$`。
6. 后端 API 测试：私有模式未登录 `401` / 跨域 `403`；墓碑态写入与导入返回 `404` 且不复活目录；50 并发 `POST` 零丢写；`PATCH` `expected_rev` 冲突返回 `409`；`ann_id`、章内页码边界、`8MB`/请求体超限校验；Markdown 多行引文转义、绝对链接/`include_links` 与 `filename*=UTF-8''` 编码校验；JSON 导出→导入同哈希幂等合并、异哈希默认 `409` 与 `allow_hash_mismatch=true` 放行；全书架 `.zip` 导出跳过墓碑/无笔记书籍且文件名无路径穿越。
7. 性能基线：单章 1,000 条高亮的首屏锚定与增量解锁重锚耗时。
