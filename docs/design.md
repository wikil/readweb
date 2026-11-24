# ReadWeb 顶层设计纲领（Architecture & North Star）

状态：正式纲领 v1.1
定位：本项目跨版本演进的顶层架构宪章，定义产品终局、核心契约、分层边界与分阶段路线图。技术栈与视觉设计规范见 [docs/tech-spec.md](tech-spec.md)，各阶段具体施工细节见 `docs/v*-plan.md`；早期离线翻译方案已归档至 [docs/archive/bilingual-translation-design.md](archive/bilingual-translation-design.md)（仅作历史参考，不再执行）。

---

## 1. 产品愿景与核心哲学

### 1.1 终局形态：面向所有读者的零门槛 Web 阅读工作台

将**任意格式的读物**（PDF 论文、千页教材、EPUB 电子书、网页文章、Markdown、DOCX 等）按需转化为**干净、语义化、标准化的网页**，在浏览器中提供一体化的导入、管理与阅读体验：

1. **全流程 Web 化，零使用门槛**：产品的最终交付形态是开箱即用的 Web 工作台（本地双击启动或私有部署），而非仅供开发者使用的命令行脚本。非技术用户打开浏览器拖入文件，即可完成从导入到阅读的全闭环。
2. **即开即读，随滚动渐进解锁（Progressive Unlock）**：彻底摒弃“整本书全量解析几十分钟才能看第一页”的批处理模式。目标是**千页 PDF 导入至展示目录与首屏页面骨架 < 2 秒**；用户读到哪一页、滑到哪一章，后台才按视口优先级实时将该区域转化为流式 HTML。
3. **不造封闭轮子，放大浏览器插件生态**：平台自身**绝不重造**翻译引擎、划词词典、TTS 朗读或封闭笔记系统，而是把“生成对浏览器扩展生态高度友好的语义化 DOM”做到极致，让**沉浸式翻译**（双语对照）、**沙拉查词/欧路**（划词查词）、**Hypothesis/Readwise**（高亮批注）以及**侧边栏 AI 伴读插件**原生无损接管。

---

## 2. 三大架构基石（跨版本不变契约）

### 2.1 内容分片与渐进式按需解析（Slice-Based Progressive Model）

底层存储与调度以**内容分片（`Slice`，支持 `kind: page | chapter | section`）**而非“整书单文件”为最小原子单元——对固定版面 PDF 按物理页分片（`kind="page"`），对未来接入的 EPUB / Markdown / 网页则按章节分片（`kind="chapter" | "section"`）：

```mermaid
sequenceDiagram
    participant U as 浏览器阅读页
    participant S as Web 服务 & 优先级调度器
    participant P as 独立解析 Worker 进程 (PdfParserPlugin)

    U->>S: 1. 拖入读物 (如 1000 页 PDF)
    S-->>U: 2. 轻量探针提取页数、宽高比与书签目录，目标 <2s 打开阅读器
    U->>S: 3. 进入首页或点击目录空降至第 60 页
    S-->>U: 4. 未解锁分片立即返回原页清晰 WebP 图占位（按真实宽高比预留尺寸，零白屏）
    S->>P: 5. 将当前视口 [p60..p62] 插入最高优先级队列 (P0) 抢占式解析
    P-->>S: 6. 分片解析完成，按解析器命名空间落盘 JSON 缓存并生成 HTML
    S-->>U: 7. SSE 推送，前端单向将占位图热替换为流式 HTML + KaTeX（保持视口滚动锚定）
    U->>S: 8. 向下滚动阅读 (IntersectionObserver 上报视口推进)
    S->>P: 9. 滑动预读窗口 (P1) 提前解锁后续相邻分片，跨页断句自动合并为完整段落
```

- **三级抢占优先级**：`P0`（当前可视分片，最高抢占）→ `P1`（顺向滚动预读窗口，提前 3–5 页解锁）→ `P2`（空闲后台慢速补全，可选开关）。
- **内容寻址与多引擎隔离缓存**：文档以文件内容哈希标识（确保批注插件所需的 URL 永久稳定），分片缓存按解析器与版本隔离落盘（`<doc_id>/slices/<parser_id>/s0060.json`），支持随时切换或并存对比不同解析引擎而不互相污染。

### 2.2 双层可插拔解耦架构（Two-Level Plugin Architecture）

文档解析技术（尤其是多模态 VLM 与版面分析）迭代极快，且不同读物对“速度 vs 复杂公式精度”诉求不同。系统采用**双层插件化**隔离变化：

```text
                       ┌─ PdfAdapter ──► PdfParserPlugin (纯解析插件：输入页码，输出块与归一化坐标)
                       │                   ├─ Docling VLM / Granite-Docling-MLX (端到端行内+独立公式)
                       │                   ├─ Docling Standard (模块化版面与复杂表格)
读物输入 ──► InputAdapter ──┤                   └─ Marker / dots.ocr / MinerU (可选扩展或子进程隔离插件)
           (格式级插件)  ├─ EpubAdapter (v3)
                       └─ Url / Markdown / DocxAdapter (v3)
                                │
                                ▼
                     统一内容分片中间表示 (Slice IR)
                                │
                                ▼
                     语义化 HTML 渲染器 & Web 工作台
```

1. **第一层：`InputAdapter`（输入格式插件）**：屏蔽 PDF、EPUB、网页 URL、Markdown、DOCX 等源格式差异，统一向核心层输出目录骨架（无内置书签时退化为页码骨架或标题抽取）与 `Slice` 分片序列。
2. **第二层：`PdfParserPlugin`（PDF 解析内核插件）**：职责严格限定为“输入 PDF 与页码，返回结构化语义块及左上角原点归一化坐标”，不感知磁盘路径与裁图细节。更换或混用解析引擎时，上层调度器、缓存存储与 HTML 渲染器无需改动。

### 2.3 浏览器插件友好 DOM 契约（Plugin-First HTML Contract）

所有渲染到浏览器的阅读页面严守以下五条铁律：

1. **连续自然文档流（跨页不断句）**：
   - 正文直接置于 `<main> -> <article>` 下的语义化 `<p>`、`<h2>`、`<figure>`、`<table>` 中，**严禁使用 `iframe`、`Shadow DOM` 或 `position: absolute` 碎行拼接**。
   - **已解锁的连续分片合并为连贯段落流**：跨页断开的句子在渲染时合并为同一个 `<p>`（页分界仅作为侧边零干扰锚点呈现），仅**未解锁分片**使用独立占位容器（`<section class="slice-placeholder">`），杜绝双语翻译插件将跨页长句劈成两截残句。
2. **不可译元素双重锁定**：所有行内公式、独立公式、伪代码块、公式编号、页码锚点一律在 HTML 标签上声明 **`translate="no" class="... notranslate"`**。行内公式作为 `<p>` 内的 `<span class="math-inline notranslate" translate="no">`，确保翻译插件按完整句子理解上下文、保留公式原样并按中文语序自然重排。
3. **附属控件脱离正文选择流**：页码微标等辅助按钮必须设置 `user-select: none` 并置于独立槽位，杜绝划词复制或全文翻译时混入页码杂音。
4. **原生复制还原 LaTeX**：默认集成离线本地打包的 KaTeX 与 `copy-tex` 扩展，`Cmd+C` 复制含公式段落粘贴给 AI 或笔记软件时，剪贴板自动输出干净的 `$...$` LaTeX 源码。
5. **一键原页图像回溯（可信兜底）**：点击任意页码微标或独立公式核对按钮，即可通过原生 `<dialog>` 对照原 PDF 页面图像或高清裁图，消除“怕解析器识别错符号”的顾虑。

---

## 3. 分阶段演进路线图（Phased Roadmap）

遵循**“样本由小到大、能力分批交付、架构一次对齐”**的原则，分三期推进：

| 版本 | 阶段主题 | 核心目标与交付范围 | 验证样本梯队（`local/`） |
|---|---|---|---|
| **v1** | **极简端到端内核** | 1. 快速实测验证首发解析器（`Docling VLM / 标准管线`）的行内公式能力，确立干净的 `PdfParserPlugin` 协议；<br>2. 跑通 `PDF 指定页 -> Slice 隔离缓存 + 基础跨页合段 -> 插件友好 HTML + 原页核对` 最小核心链路及契约单测；<br>3. 提供轻量本地 Web 预览页，在真实浏览器里配合沉浸式翻译跑通短篇论文阅读闭环。 | 小样本优先：<br>• `14-attention-is-all-you-need.pdf`<br>• `20-coffee-automaton.pdf`<br>• `23-scaling-laws-neural-language-models.pdf` |
| **v2** | **零门槛 Web 工作台与渐进解锁** | 1. 上线完整的 **Web 书架与拖拽导入界面**（阅读列表、进度自动记忆、目录跳转），让非技术用户零命令行使用；<br>2. 上线 **独立 Worker 进程池 + `P0/P1/P2` 抢占式优先级队列 + SSE 实时流式推送 + `IntersectionObserver` 随滚动逐步解锁**；<br>3. 实现未解锁页等比原图占位、解锁动态合并跨页断段及视口滚动锚定。 | 千页大书实战：<br>• `The-Nature-Of-Computation.pdf`（1004 页） |
| **v3** | **多格式通吃与深度精修生态** | 1. 扩展 `EPUB`、`网页 URL（Readability）`、`Markdown`、`DOCX` 输入适配器；<br>2. 补充硬核教材精细排版优化（边栏注记抽离、定理/证明/习题专属呈现）；<br>3. 增加已解锁内容全文搜索、网页内随手纠错微调、以及**一键打包导出独立纯静态网站**离线分享能力。 | 多格式真实书库与复杂长教材全集 |

---

## 4. 模块划分与技术选型原则

```text
src/readweb/
  core/        # 数据模型 (Slice, Block, InlineRun, DocumentMeta) 与内容寻址分片仓库
  adapters/    # InputAdapter 接口 + PDF 适配器 (探针/光栅化/裁图) + plugins/ (纯解析引擎集)
  renderer/    # Slice -> 连续语义 HTML 渲染器 + static/ (CSS, 极简 JS, vendor/katex/)
  app/         # FastAPI 本地 Web 工作台 (书架、阅读路由、Worker 调度与 SSE) + 辅助 CLI
```

- **运行环境基线**：Python 3.12（`uv` 管理），充分利用本机 Apple Silicon（`arm64` MPS / MLX 统一内存加速）。
- **轻量少依赖**：Web 层采用 `FastAPI + Jinja2 + 原生 CSS + 极简 Vanilla JS（EventSource / IntersectionObserver / <dialog>）`，不引入重型前端构建框架，最大化浏览器扩展对 DOM 的兼容性与长期可维护性。
- **易打包分发**：因前后端高度内聚于单一本地 Web 服务，后续面向普通用户交付时可直接封装为双击启动器（自动拉起服务并打开默认浏览器进入书架）。
