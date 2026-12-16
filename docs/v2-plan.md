# ReadWeb v2 实施计划（大书渐进阅读与零门槛工作台）

> **状态**：已完成（带明示外部边界条件）。Task 1–5 已结项。免费 OXR 首段耗时和浏览器冷屏翻译的实测限制、使用建议见下文及 [v2 验收记录](spikes/v2-acceptance.md)。

所属纲领：[docs/design.md](design.md) ｜ 技术与视觉规范：[docs/tech-spec.md](tech-spec.md) ｜ 前置基线：[docs/v1-plan.md](v1-plan.md) · [v1 验收记录](spikes/v1-acceptance.md)
阶段定位：`v2` 产品化核心跃迁版——**将 v1 的“CLI 预解析 + 静态章节预览”内核升级为面向千页大书与普通读者的零门槛 Web 阅读工作台：打通“拖拽流式导入（`< 2s` 见目录与原页）→ 阅读游标按需调度 → 跨页扣留未决段差分与 SSE 实时解锁 → 零跳动滚动锚定 → 内链跳章与进度续读 → 引擎配置与全模式安全防护”全闭环**。
文档版本：v2.1（已完成独立架构审查并收敛全部 P0/P1 边界与安全契约）

---

## 1. v2 策略与边界

### 1.1 基于 v1 实测与架构审查的核心工程决策

1. **服务端原生 MathML + 未决区间槽位（`SegmentSlot`）差分驱动的渐进解锁**：
   - v1 Task 0b 已实测拍板**服务端直出原生 MathML**（消除前端 KaTeX 渲染竞态与 `textContent` 三重重复）。因此 v2 的 SSE 推送片段在服务端生成时即已完成跨页段落缝合、浮动体后移、断词连字符消解、HTML/MathML 白名单清洗与公式定型。
   - **跨页缝合唯一真相源留在服务端 `renderer/flow.py`**：前端 `reader.js` **不复刻**任何跨页续接、浮动体桥接或对称释放逻辑。服务端通过纯函数 `assemble_slots()` 将 `<article>` 章节流确定性地分解为**“已定型正文节点（`Finalized`）”**与**“未决区间槽位（`SegmentSlot`，`<section class="slice-placeholder" data-slot="...">`）”**（解决单页首尾同时扣留、尾随浮动体与纯浮动体桥接页顺序同构问题），每次仅向客户端推送对连续未决槽位的原子 `replaceWith` 指令。
   - **单调性与顺序无关同构契约（Monotonicity & Confluence，作用域 `<article>`）**：对任意单调增长的终态页集 $S \subseteq S'$，$S$ 下已产出的每一个 `Finalized` 节点在 $S'$ 下必以**完全相同的 HTML 结构与严格一致的相对顺序**出现；无论章节内各页按正序、逆序还是中间跳读乱序完成，渐进替换最终形成的 `<article>` DOM 树与全章就绪后冷刷新（SSR）直出的 `<article>` DOM 树严格同构（`<article>` 之外的 `<nav class="contents">` 允许在无书签文档上增量追加新发现的标题）。
2. **`TextLayerIndex` / `LinkIndex` 导入即后台预建 + 前台优先闸门（不拆分临时 Slice）**：
   - v1 在 1004 页教材上实测 `probe` 仅 `0.085–0.180s`、`textlayer.json` 全书构建仅 `1.90–2.20s`，远快于单页解析耗时（`6–12s`）。因此 v2 **不拆分**“单页临时 Slice + 全书索引后二次重写”（避免违背单向 DOM 契约）：导入完成 `probe` 落盘 `meta.json` 后立即在后台构建 `textlayer.json` 与 `links.json`，通过进程内 `Event` 通知等待归一化的任务。
   - **PDFium 公平让锁与句柄安全**：`pypdfium2` 全局非线程安全且依赖 `weakref.finalize` 释放底层句柄，而 CPython `RLock` 不保证公平（紧凑循环重获锁仍会饿死前台原页渲染）。v2 引入**前台优先闸门（`InteractivePdfGate`）**：后台索引按 **`~15ms` 时间预算分批**，在锁内 `try/finally` 显式关闭 `PdfDocument`/`PdfPage`/`PdfTextPage`（严禁句柄逃逸到锁外由 GC 异步析构），每批释放锁后检测若有前台 `probe` 或 `page_image` 等待则主动挂起让行，确保首屏原页占位图即时响应。
3. **章节语种一次性持久化（提供稳定的首屏语种信号）**：
   - v1 扩展实验已证实 `<html lang>` 为空会导致沉浸式翻译与 Chrome 内置翻译不自动触发，且若首访按文本层抽样、刷新后改按 `slices` 抽样可能导致语种翻转。
   - v2 在上传时抽取最多 24 页文本，按章确定语种并将 `chapter_languages: dict[str, str]` 写入 `meta.json`。首屏 SSR 直接读取该值，`textlayer.json` v3 复用同一结果，索引和解析完成后刷新也保持相同的 `<html lang>`。混合读物中语种未明的短章或扫描章继承抽样所得的多数语种。纯扫描读物在首个可判定语种的 OCR `Slice` 抵达时回填对应章节。
4. **解析引擎路线与双轨千页压测（继续暂缓本地权重，严守版权红线）**：
   - 本阶段继续暂缓本地 `Docling`（Granite-MLX / 标准管线）模型权重部署，以 `oxr-api`（支持配置自有端点 `base_url` 与 `api_key`）推进 v2 内核与工作台；调度器严格按 `EngineInfo`（`remote`、`max_concurrency`、`supports_ocr`）抽象执行池，保留 `DoclingParser` 单 Worker 子进程接口兼容。
   - `oxr-api` 默认 `max_concurrency=2`（设置页可调至 1–4）。P0 按续接信号安排邻页。端点允许并行时，两页可在一轮内就绪。首段若只依赖当前页，并发无法缩短该页自身的解析时间。限流、端点排队或连续跨页扣留都会延长等待。
   - **双轨千页验收**：受版权保护的 `The-Nature-Of-Computation.pdf`（1004 页）**严禁上传免费第三方 API**，仅在本地用于零上传全链路压测（流式上传入库、`< 2s` 目录、千页前台优先锁索引、原页占位、印刷页码、PDF 内链跨章跳转、测试专用回放/延迟插件下的大章游标抢占与滚动锚定）；真实 `oxr-api` 渐进解析验收改用存放于 `local/` 的**公开许可长文档样本**（`>= 200` 页开源教材或公开技术专著 PDF）。
5. **补齐文本层“按位置连续缺词”完整性校验盲区**：
   - 针对 v1 验收暴露的“稠密页词袋召回率 `>= 0.97` 但可能放过 4–7 词短标题或短句漏失”盲区，在 `pipeline/normalize.py` 增加基于字符位置框与同栏行聚类的**连续缺词检测（`max_missing_run >= 4`）**，修复 `textlayer.json` 严格版本校验，直接基于 v1 已缓存的 81 页 `raw/` 离线复算并以硬性误报上限验收。
6. **极简分片存储、轻量启动与全模式纵深安全**：
   - 继续沿用内容寻址文件分片 + 严格有序细粒度 `FileLock`（不在网络 I/O 期间持文件锁，SSR 与差分路径纯只读），**v2 不引入 SQLite**（留待 v3 全文搜索 `FTS5`）。
   - 分发锁定为 **“轻量一键启动器（全 CLI 子命令统一默认走系统标准用户数据目录，自动开浏览器）+ 非 root `Dockerfile` + 全模式安全基线（回环模式防 DNS Rebinding / 跨站 SSE 盗刷，非回环/反代模式强制鉴权）”**。

### 1.2 v2 范围与延后项

- **v2 必做闭环**：
  - **M0 完整性校验与底层索引**：按位置排除的同栏连续缺词 `>= 4` 检测（81 页回归验证）、`InteractivePdfGate` 前台优先公平让锁、`links.json` 内链提取与稳定跨章跳转、持久化章节语种与裁图固有宽高。
  - **M1 渐进阅读内核**：未决区间槽位 `assemble_slots` 与单调性属性验证、瞬态/终态失败分离与世代化（generation）Singleflight 调度器、只读无副作用 SSE 实时差分与动态槽位重连对账、跨浏览器零双重补偿滚动锚定、印刷页码展示与跳页、基于页标包络的阅读进度记忆、用户主动触发的单页/单章换引擎或重解析（整章重载 + 跨标签页失效提示）。
  - **M2 零门槛工作台**：Web 书架（封面缩略图、解析与阅读进度、继续阅读、墓碑式安全删书）与真流式上传、引擎设置面板（密钥与端点强绑定、`0600` 存储与掩码回显、防 SSRF 连接测试、首次远程隐私确认、未缓存页数预估）、统一数据目录的一键启动器与 `Dockerfile`、全模式 Host/Origin 防护与私有部署会话鉴权。
- **明确延后至 v3**：
  - 本地 `Docling` 模型权重的部署评测与默认本地引擎拍板；
  - **单块手动“回退为原页裁图”的持久化覆盖**（当前 `Block.id` 随重解析或换引擎会变化，块级持久状态须建立在稳定块锚点之上，留与 v3“网页内纠错覆盖层”统一设计；v2 通过“单页重解析/换引擎 + 原页 `<dialog>` 对照”完成纠偏闭环）；
  - `EPUB` / `URL` / `Markdown` / `DOCX` 适配器、基于 `role` 的定理/证明/算法排版精修与脚注重排、全文搜索、个人离线归档导出。

---

## 2. 核心架构与协议规格

### 2.1 数据模型与存储扩展（向后兼容 v1 缓存）

```text
<data_root>/                               # 全命令统一默认走系统标准数据目录；--store 或 READWEB_STORE 可覆盖
  config.json                              # 全局工作台配置与引擎凭据（0600）
  .session_secret                          # 随机生成的 32 字节会话签名密钥与吊销 epoch（0600）
  .uploads/                                # 同文件系统流式上传临时区（校验后 os.replace 入库）
  8f3c2a19d4e1/                            # doc_id = sha256[:12]
    source.pdf
    meta.json                              # DocumentMeta（导入即冻结，新增 chapter_languages）
    state.json                             # DocumentState（扩展 render_gen、page_overrides、progress 等）
    textlayer.json                         # TextLayerIndex v3（校验 version，复用上传时的 chapter_languages）
    links.json                             # LinkIndex v1（PDF 内链与外链注释索引）
    pages/p0003.webp                       # 引擎无关原页图（immutable 长缓存）
    engines/<engine>@<compat>-<hash8>/
      info.json                            # EngineInfo（供 EngineRegistry 按命名空间重建或读取元信息）
      raw/p0003.json                       # PageResult（仅 ok 或 fatal 终态落盘；扩展 error_kind / retry_after）
      slices/p0003.json                    # Slice（PageSignals 新增 max_missing_run）
      crops/p0003-b02.webp                 # 裁图 URL 附带 slice 摘要 ?v= 防重解析陈旧缓存
```

#### 1. `PageResult` 失败分类与 `PageSignals` 连续缺词检测

```python
class PageResult(BaseModel):
    page_num: int
    status: Literal["ok", "failed"]
    blocks: list[RawBlock] = []
    error: str | None = None
    error_kind: Literal["transient", "rate_limited", "fatal"] | None = None  # 新增：供调度器区分退避与落盘
    retry_after: float | None = None                                         # 新增：429 Retry-After 秒数
    elapsed_ms: int
    requested_at: datetime
    provenance: dict[str, str] = {}

class PageSignals(BaseModel):
    ends_open: bool
    starts_continuation: bool
    text_recall: float | None
    text_precision: float | None
    suspect_dropped: bool = False
    missing_words: int | None = None
    max_missing_run: int | None = None     # 新增：同栏按位置排除后的最长连续未覆盖词数
```

- **按位置排除的同栏连续缺词算法（`pipeline/normalize.py`，升版 `VERSION = "8"`）**：
  1. **构建免检可见坐标框集合 `exempt_boxes`**：汇总合法过滤的页眉页脚与页边竖排水印窄带（`ignored`）、`EquationBlock`（含渲染失败走 `/block/` 裁图的独立公式）、`FigureBlock`、**降级为裁图的 `TableBlock(table_html=None, crop=...)`**，以及本身已触发人工核对标记的 **`FallbackBlock`** 的 `bbox`。
  2. **按位置提取正文行并做同栏续行聚类**：使用 `pypdfium2` 文本页矩形/字符框接口（`count_rects`/`get_rect` 或 `get_charbox`，经 `visible_bbox()` 映射到可见页图归一化坐标），剔除中心点落在 `exempt_boxes` 内的文本片段；将剩余片段按纵坐标聚类为物理行，仅当相邻两行纵向间距在正常行距范围（`0.5×–2.0×` 页内中位行高）且横向区间属于同一栏（左边界对齐或水平投影重叠，不跨越双栏中缝或大段空白）时才串联为连续正文流。
  3. **滑动窗口判定与数学单字母去噪**：基于扣除 `inline_regions` 行内公式符号后的整页未覆盖词多重集 `remaining = ref - parsed`，在每段同栏连续词流（及落在全部 `raw.blocks` `bbox` 之外的孤立漏块行）上检查长度 `>= 4` 的连续窗口 `W`：当 `Counter(W) <= remaining` **且 `W` 中至少包含 2 个长度 `>= 3` 的纯字母词**（过滤残余单字母数学变量 `x, i, n` 与图外纯数字刻度）时，记录 `max_missing_run >= 4` 并由 `flagged(signals)` 触发页级核对告警。（注：不足 4 个词元的极短孤立标题若其词元同时在正文高频出现，仍属已知边界，在文档与验收记录中明示。）
- **`TextLayerIndex` 严格版本失效（`adapters/pdf/textlayer.py`，升版 `VERSION = "3"`）**：
  - 读取 `textlayer.json` 时校验原始 JSON 显式包含 `"version": "3"`，缺少 `version` 的 v1 缓存自动重建。v3 索引复用 `meta.json` 中上传时抽样的 `chapter_languages`，旧元数据缺少该字段时在索引阶段抽样。纯扫描读物的 OCR 语种回填写入索引。单页文本提取异常记为 `"unreliable"`，索引继续构建。

#### 2. `DocumentState`、引擎注册表与多引擎混合页支持

```python
class ReadingProgress(BaseModel):
    chapter_slug: str
    page: int                              # 1-based 物理页码（按内联 page-marker 包络计算，不依赖 Block.id）
    page_offset: float = 0.0               # 页包络内纵向相对偏移 ∈ [0.0, 1.0]
    updated_at: datetime

class DocumentState(BaseModel):
    active_engine: str = ""                # 文档默认引擎命名空间（为空时取当前配置的默认引擎命名空间）
    page_overrides: dict[int, str] = {}    # 单页引擎覆盖：物理页码(1-based) -> 引擎命名空间
    render_gen: int = 1                    # 每次破坏单调性的重解析 / 切换引擎 / 写入覆盖时自增
    progress: ReadingProgress | None = None
    last_opened_at: datetime | None = None
```

- **原子更新与 CLI 兼容**：`Store.activate()` 与 Web 端状态变更统一改为 `Store.update_state(directory, mutator)`（持 `.state.lock` 读改写），确保 CLI 执行 `readweb parse` 激活引擎时绝不抹掉已有的 `page_overrides`、`progress` 与 `render_gen`。
- **`EngineRegistry` 与按页解析上下文**：
  - 第 `n` 页生效命名空间 `ns(n) = state.page_overrides.get(n) or state.active_engine or registry.default_namespace()`。
  - **已缓存页读取与新页派发解耦**：读取已有 `Slice` 与 `EngineInfo` 直接走 `engines/<ns(n)>/info.json`（因此即使读者后来更改了远程 `base_url` 使新默认命名空间变化，v1 已缓存的 `oxr-api@1-899c96fa` 页面依然 100% 可读、无需网络也不触发隐私弹窗）；仅当第 `n` 页尚未缓存需要调用解析器时，若 `ns(n)` 对应历史不可实例化配置，则自动切至当前已启用的同族默认引擎命名空间（或提示启用引擎）。
  - **全链路按页引擎传递**：`chapter_html()` 与 `assemble_slots()` 接收按页映射 `ns_by_page: dict[int, str]` 与 `ocr_by_page: dict[int, bool]`——扫描页 `supports_ocr` 判定、`Slice` 加载，以及 `FigureBlock`、降级 `TableBlock`、`FallbackBlock`、独立公式失败 `/block/` 裁图和暂扣 `held` 裁图的 `/assets/{doc_id}/{ns(block.page)}/...?v={slice_rev}` URL 全部按 `block.page` 绑定，彻底支持同一章内多引擎无缝混排与跨页缝合。

#### 3. PDF 内链提取与冻结确定性路由（`adapters/pdf/links.py` → `links.json`）

- **完整 PDFium 提取链路（已核实 `pypdfium2 5.15.2` `raw` 接口）**：
  - 遍历 `FPDFLink_Enumerate`：优先通过 `FPDFLink_CountQuadPoints` / `FPDFLink_GetQuadPoints` 求多行折行链接的并集外框（无 QuadPoints 时回退 `FPDFLink_GetAnnotRect`），经 `visible_bbox()` 转为可见页图归一化 `bbox`。
  - 目标解析：先调 `FPDFLink_GetDest`，为空时调 `FPDFLink_GetAction` 并按 `FPDFAction_GetType` 分支：`PDFACTION_GOTO` 取 `FPDFAction_GetDest`（用 `FPDFDest_GetDestPageIndex` 取目标页，用 `FPDFDest_GetLocationInPage` 在 `has_y_val != 0` 时提取目标 `y` 并映射到可见纵坐标 `target_y ∈ [0, 1]`）；`PDFACTION_URI` 用 `FPDFAction_GetURIPath` 提取并经 `safe_href()` 过滤；忽略 `REMOTEGOTO` / `LAUNCH` 等外部文件动作。单页异常降级为空列表并写入版本号，绝不阻塞归一化。
- **文本归一化对齐**：在匹配块内 `InlineRun` 时，对链接底层文本、前后短上下文与 `plain(runs, math=True)` 采用一致的空白与数学定界符剥离对齐（兼容 OXR 将 `[12]` 或 `(3)` 包进 `$...$` 的情况；若落在 `MathRun` 内部则将整个短引用 `MathRun` 或相邻括号包裹为链接，不拆碎公式语法；无法唯一消歧时放弃绑定）。
- **与解析进度解耦的确定性内链 `href`（严守 Confluence）**：
  - TOC 分章下每个章交界页都是两章共享页（`ch[k].end_page == ch[k+1].start_page`），共享页切分结果在目标页解析前未知。为保证已解锁章节中 `<a>` 的 `href` **永不因目标页后续解析而改变**：
    1. 目标页 `P` 仅归属唯一章节 `c`：`c == current_chapter` 输出 `#page-{P}`；`c != current_chapter` 输出 `/read/{doc_id}/{c.slug}#page-{P}`。
    2. 目标页 `P` 为**多章共享边界页**：统一输出稳定跳页路由 **`/read/{doc_id}/@p{P}`**（有 `target_y` 时附 `?y={target_y:.3f}`）！点击时由服务端 `GET /read/{doc_id}/@p{P}` 实时 `302` 重定向：若第 `P` 页已解析则按 `chapter_blocks` 实际切分归属（结合 `y` 与切分标题 `bbox[1]`）定位目标章节；若未解析则按 TOC 书签在 PDF 中的原生纵坐标（`FPDFDest_GetLocationInPage`）或默认归属以 `P` 为 `start_page` 的新章跳转。`GET /api/docs/{doc_id}/resolve-page` 共用同一判定函数（印刷页码在全书存在多处匹配时返回候选列表）。

#### 4. 工作台全局配置与密钥绑定（`core/config.py` → `<data_root>/config.json`）

```python
class OxrEngineConfig(BaseModel):
    enabled: bool = False
    privacy_acknowledged_at: datetime | None = None
    base_url: str = "https://free-oxr.somark.cn/api/v1"
    api_key: str | None = None
    max_concurrency: int = Field(default=2, ge=1, le=4)
    allow_background_p2: bool = False

class AppConfig(BaseModel):
    default_engine: str = "oxr-api"
    oxr: OxrEngineConfig = OxrEngineConfig()
```

- **密钥与端点强绑定**：当 `POST /api/settings` 修改 `base_url` 的 origin（协议/主机/端口）时，若请求未同时提交新 `api_key`，**强制清空原 `api_key` 并重置 `privacy_acknowledged_at = None`**，防止通过篡改 `base_url` 套取已存密钥或静默将页面发往未知第三方。
- `config.json` 以 `0o600` 原子写入；`GET /api/settings` 仅返回 `has_api_key: bool` 与末尾掩码。

---

### 2.2 阅读游标调度器、并发隔离与锁序（`src/readweb/pipeline/scheduler.py`）

```mermaid
flowchart LR
    V["浏览器视口页标包络探测<br/>(250ms 停留防抖)"] -->|POST /cursor| S["CursorScheduler<br/>(游标会话 + Pinned 文档任务)"]
    SSE["只读 EventSource /events<br/>(可见态驻留, 隐藏态休眠)"] <--|dirty 串行差分推送| S
    S -->|"P0: v → 启发式邻页排序<br/>P1: v+2..v+5<br/>P2: 空闲补全(远程默认关)"| Q["单页抢占队列 +<br/>世代化 Singleflight (doc, ns, page, gen)"]
    Q -->|remote=True| R["远程引擎工作池<br/>(独立 Client, 共享 429 冷却闸门)"]
    Q -->|remote=False| L["本地引擎独立子进程池<br/>(max_concurrency=1, 空闲回收)"]
    R & L -->|"transient: 内存冷却重试(不落盘不释放)<br/>ok / fatal: 等索引 Event → normalize → 短锁落盘"| C["slices/ 原子提交"]
    C -->|唤醒章节 dirty Event| S
```

1. **优先级队列、任务归属与 `P0` 启发式排序**：
   - **`P0`（视口即时窗口）**：`v` 及相邻页 `v+1`、`v-1`（含跨页缝合所需章界页）。若 `textlayer` 显示第 `v` 页首非空字符为小写字母或续接标点（疑似续接上页），按 `v → v-1 → v+1` 排序；否则按 `v → v+1 → v-1` 排序，使默认 `max_concurrency=2` 下绝大多数跳读在**单轮并发往返**内即可产出首个闭合段落。
   - **`P1`（顺向预读）**：`v+2 .. min(end_page, v+5)`；**`P2`（空闲补全）**：对 `remote=True` 默认关闭。
   - **游标任务 vs Pinned 文档任务分离**：由 `POST /cursor` 产生的 `P0/P1` 游标任务绑定 `client_id`（客户端断开或切后台关闭 SSE 宽限 `2s` 后自动撤下未派发项）；由用户点击 `POST /reparse`（单页重试/换引擎、重试本章失败页、解析本章剩余 N 页）显式发起的任务标记为 **`pinned`** 挂在 `doc_id` 上，**绝不因随后的 `window.location.reload()` 或切换标签页而被注销**。
2. **瞬态失败与终态失败严格分流**：
   - 普通 `transient` 退避 0.5、1 秒，最多重试两次。`rate_limited` 独立计数，最多重试四次，按 `Retry-After` 等待，单次服务端提示上限 300 秒。缺失或无效时按 5、10、20、40 秒各加 0–25% 抖动。同一引擎命名空间共用最晚冷却截止时间。429 后有效并发降为 1，冷却后新派发的请求每连续成功四页增加一路，最多恢复至用户配置值。旧在途成功和本地缓存重算不计入回升。
   - 在途任务被游标抢占且已无其他归属时，瞬态响应仍更新引擎冷却，但不再排队或标记失败，读者滚回可重新派发。仍有归属的任务在自动重试耗尽后才在内存记为 `transient_failed`，滚回该页不自动重启请求，通过 SSE 提示显式重试。**不写失败的 `raw/` 或 `slices/`，不释放相邻扣留段**。强制重跑失败仍保留已有可读缓存。
   - **`fatal`**（不可恢复的 `4xx`、协议/图像异常）：落盘 `status="failed"` 的 `raw` 与 `slice`，对称释放相邻页扣留段。
3. **世代化 Singleflight、重解析安全保护与严格锁序**：
   - **读写彻底分离**：SSR（`chapter_html`）与 SSE 差分仅调用纯只读 `load_ready_slice()`（若发现 `raw/` 存在但 `normalizer_version` 升级需重算，投递给后台调度器秒级重算并通过 SSE 推送，**绝不在 HTTP 请求线程内跑归一化或建索引**）。
   - **世代化 Singleflight（解决在途任务与 `force=True` 竞态）**：调度器维护 `gen[(doc_id, ns, page)]`。普通请求复用在途同 `gen` 任务；`force=True` 递增 `gen` 并启动新任务（旧 `gen` 在途任务返回后校验 `gen` 过期即丢弃结果）。`force=True` 在新任务拿到有效结果前**保留原 `raw/pNNNN.json` 不提前删除**（新结果落盘 `ok` 时一并清理旧 `crops/pNNNN-*.webp` 并原子替换 `raw`/`slice`，若新请求遇瞬态错误则不损毁既有可读缓存）。
   - **禁止跨网络持文件锁与全局锁序**：进程内并发由 Singleflight 协调，`.pNNNN.lock` 仅在最终 `< 5ms` 写盘提交时获取；全局严格遵守锁序 **`.state.lock` → `.pNNNN.lock` → `InteractivePdfGate (PDF_LOCK)`**（持有 `PDF_LOCK` 期间严禁再获取任何 `FileLock`），彻底消除死锁。
4. **连接池与优雅退出保护**：
   - `/assets/{doc_id}/pages/{page}` 原页光栅化挂载独立的 `anyio.CapacityLimiter(4)` 并在获锁前检查客户端断连，避免快速滚动百页懒加载图占满 FastAPI 默认线程池饿死 `/cursor`。
   - 应用 `lifespan` 关闭时广播退出事件唤醒所有 SSE 生成器，关闭后台工作池（`cancel_futures=True`），并为 `uvicorn` 配置 `timeout_graceful_shutdown=3`。

---

### 2.3 未决区间槽位（`SegmentSlot`）差分与 SSE 协议（`renderer/flow.py` · `reader.js`）

#### 1. 未决区间槽位模型与单调性保证

重写纯函数 `assemble_slots(meta, chapter, slices, index, ns_by_page, ocr_by_page) -> list[FinalizedItem | SegmentSlot]`：

- **每一页在章节流中的三段式分解**：
  1. **未解析页 `p`**（含内存 `transient_failed` 页）：产出独立单页槽 `SegmentSlot(id=f"p{p:04}:full", pages=[p], ...)`（带 `id="page-{p}"` 锚点）。因此第 60 页解锁时，第 `1..58` 与 `62..100` 页各自的 `pNNNN:full` 槽节点在 DOM 中完全不动、原页图零重绘！
  2. **终态不可解析页 `p`**（已落盘 `fatal` `status="failed"` 或无文本层扫描页且 `ocr_by_page[p]==False`）：本身已无未来演化可能，直接产出为**已定型占位卡片**（触发邻页释放；后续若用户重试或换引擎，递增 `render_gen` 走整章重载）。
  3. **已解析正常页 `p`（`status="ok"`）**：
     - 若整页无正文块（`float_only` 纯浮动体页）且左侧存在未闭合扣留段、右侧相邻页未决，或整页仅有唯一正文段且首尾至少一端未决并导致整页顺序待定：整页保持为未决桥接槽 `SegmentSlot(id=f"p{p:04}:hold", ...)`；
     - 否则精确切分为：
       - **可选左未决头槽 `p{p:04}:head`**：当首正文段 `starts_continuation=True` 且左邻未决时设立，封闭收纳 `Marker(p)`、`Warning(p)`、页首前导浮动体及该首段 `P_head`（`id="page-{p}"` 位于此头槽内）；
       - **已定型核心区（`FinalizedItem` 序列）**：页内所有不依赖外部未决页的块（当无左未决头槽时，`Marker(p)` 与 `Warning(p)` 在此直接定型；当跨页段落已在两侧闭合时，`Marker(p)` 直接定型在合并 `<p>` 内部，修复 v1 `flow.py:164` 父段扣留时块级 `Marker` 外泄问题）；
       - **可选右未决尾槽 `p{p:04}:tail`**：当末正文段 `ends_open=True` 且右邻未决时设立，封闭收纳该尾段 `P_tail` **及页末所有位于 `P_tail` 之后的尾随浮动体/脚注**（不含 `Marker(p)`，彻底杜绝重复 `id="page-{p}"` 与尾随浮动体抢跑定型！）。
- **相邻未决边界聚合与稳定槽 ID**：跨页边界两侧紧邻的未决碎片（如 `p0059:tail` + 纯浮动体桥接 `p0060:hold` + `p0061:head`）在尚未闭合时合并为一个连续 `SegmentSlot(id="seg-p0059:tail..p0061:head")`，一旦缺口页抵达闭合，整个连续槽集合一次性原子替换为 `[合并 <p>, 后移浮动体..., 新定型块...]`。
- **占位槽零文本铁律**：`<section class="slice-placeholder notranslate" translate="no" data-slot="...">` 内部的状态提示与暂扣裁图说明一律采用 `data-state-label="..."` + CSS `::before { content: attr(data-state-label) }` + `aria-label` 渲染，**零可见文本节点**，彻底避免动态状态文字污染 `article.textContent`、`Cmd+F` 搜索及 Hypothesis `TextPositionSelector` 字符偏移！

#### 2. 只读无副作用 SSE 与串行差分对账（`GET /api/docs/{doc_id}/chapters/{slug}/events`）

- **请求参数**：`gen=<render_gen>&slots=<当前活动 DOM 中按序排列的 data-slot 列表>`（**无 `cursor` 参数，纯只读订阅**；跨站 `Sec-Fetch-Site: cross-site` 直接 `403`）。
- **消除 SSR ↔ SSE 空窗竞态的服务端单协程循环**：
  1. 连接建立后**先注册**该章节的 `dirty` `asyncio.Event` 监听，**再读取**当前磁盘 `state.render_gen` 与 `slices`（确保 SSR 渲染完到 SSE 连上这几十毫秒内刚落盘的页 100% 在首轮对账中被捕获！）；
  2. 若 `state.render_gen != client_gen`，立即下发 `invalidate` 事件并结束本流；
  3. 否则维护该连接专属的 `tracked_slots: list[str]`（初始为客户端上报的 `slots`），在单一串行协程内每次被 `dirty` 唤醒时基于**最新全量 `slices`** 与 `tracked_slots` 计算有序非重叠的 `unlock` 替换批次（即使后台 2–4 页同一毫秒落盘，也合并为同一次无冲突差分，绝不并发算出重叠槽位！）。
- **客户端动态重连与休眠节流（`reader.js`）**：
  - **动态 URL 重连**：原生 `EventSource` 自动重连会冻结初始 URL 中的旧 `slots`。`reader.js` 在 `onerror` 时主动调用 `es.close()`，从当前 `<article>` 实时采集剩余 `[data-slot]` ID 列表重建连接；若收到任何 `replace_slots` 在当前 DOM 中不连续或缺失，绝不静默丢弃，立即主动重连对账。
  - **后台标签页连接释放**：监听 `visibilitychange`——标签页隐藏满 `5s` 主动关闭 SSE 释放浏览器 HTTP/1.1 同源连接槽（避免开 6+ 章节标签页卡死同源请求），切回前台瞬间采集当前 `[data-slot]` 重连补齐离线期间完成的解锁。

---

### 2.4 视口滚动锚定、页标包络进度与整章重载交互

1. **零双重补偿、防惯性打断的跨浏览器滚动锚定**：
   - **唯一锚定源**：在 `<article>`（或所有 `.slice-placeholder` 及替换事务帧）声明 `overflow-anchor: none`，禁用 Chrome/Firefox 原生锚定，杜绝与 JS `scrollBy` 叠加产生双倍反向跳动。
   - **惯性滚动避让**：监听 `wheel` / `touchmove` / `scroll` 记录最近滚动时间戳；若读者正在滚动中（距上次滚动 `< 150ms`，如 macOS 触控板惯性滑行）且待替换槽位于当前视口上方或视口内，将 `unlock` 片段暂存客户端队列，待滚动静止 `150ms` 后一帧批量应用（位于视口底线以下的槽位替换不影响上方滚动偏移，可直接静默替换）。
   - **页内比例选锚**：若视口顶线落在正常块或未替换槽上，按该节点 `getBoundingClientRect().top` 精确补偿；若读者正停在被替换槽内部第 `K` 页的相对高度 `r ∈ [0, 1]` 处，替换后定位到新插入的第 `K` 页节点包络的同比例 `r` 位置，并在同一渲染帧内调用 `window.scrollBy({ top: delta, behavior: "instant" })`。
   - **全裁图固有尺寸**：`FigureBlock`、降级 `TableBlock`、`FallbackBlock`、**独立公式失败回退 `/block/` 裁图**及 `held` 暂扣裁图全部在服务端输出由 `bbox × PageInfo` 计算的 `width` / `height` 属性，彻底消除懒加载解码引发的二次位移。
2. **基于 `page-marker` 包络的阅读游标与进度记忆**：
   - 跨页缝合段的 `<p>` 首标签 `data-page` 仅记录起始页，不能直接代表跨页下半段。`reader.js` 以文档流中依次出现的 `<a class="page-marker" data-page="N">`（含缝合 `<p>` 内部的内联页标与未决槽页标）划分每页真实纵向区间包络，据此计算视口主导页 `v`（`250ms` 停留防抖后 `POST /cursor`）及阅读进度 `(chapter_slug, page, page_offset)`。
   - 解析页标时排除译文副本并按物理页去重。视口、进度、滚动补偿和片段跳转共用原文锚点，不删除扩展节点。
   - 进度同时写 `localStorage` 与节流 `POST /progress`（切后台用 `fetch(..., { keepalive: true })` 带同源头保存）；恢复时对比本地与服务端 `updated_at` 取最新一条；若恢复的目标页为共享边界页且解析后整页归入相邻章，自动平滑接力至实际承载该页的章节。
3. **重解析与换引擎的整章重载铁律**：
   - 凡针对**已达终态页**（`status="ok"` 或已落盘终态 `status="failed"`）触发重试、强制重跑或切换单页/单章引擎，后端在递增 `state.render_gen`、写入 `page_overrides` 并登记 `pinned` 解析任务后：
     - 发起方标签页经用户确认（明示已生成译文将随刷新重新翻译）后立即 `window.location.reload()`；
     - 同一文档受影响章节的其他打开标签页通过 SSE 收到 `invalidate` 事件，暂停后续槽替换并在顶部展示非侵入式提示条（“解析结果已更新，点击刷新本章”），保护后台标签页已有双语译文不被突袭冲掉。

---

### 2.5 Web 工作台、真流式导入、一键启动与全模式安全架构

#### 1. HTTP 与 API 路由表（`src/readweb/app/web.py`）

| 方法与路径 | 用途 | 关键机制 |
|---|---|---|
| `GET /` | 零门槛书架工作台 | 拖拽/选文件上传、首页缩略图卡片、解析/阅读进度、“继续阅读”、删除入口 |
| `POST /api/docs` | 真流式导入 PDF | 直接消费 `request.stream()`（`Content-Type: application/pdf` + `X-Filename`），边写 `<store>/.uploads/` 边算 `sha256`、超限（默认 `500MB` / `5000` 页上限）中途即刻断流返回 `413`，同文件系统 `os.replace` 免二次哈希/拷贝 |
| `DELETE /api/docs/{doc_id}` | 墓碑式安全删书 | 内存标记墓碑 + 取消任务 → 原子重命名至 `.trash-<id>` → 广播 SSE `gone` → 后台 `rmtree`，杜绝在途任务重建孤儿目录 |
| `GET /read/{doc_id}` | 书籍目录总览 | 展示印刷页码区间、各章解析进度、“继续上次阅读” |
| `GET /read/{doc_id}/@p{page}` | 共享页确定性跳页路由 | 按当前页切分状态或冻结 TOC 纵坐标 `302` 到实际承载章节 `#page-{page}` |
| `GET /read/{doc_id}/{slug}` | 章节渐进阅读页 | 纯只读 SSR（带 `data-render-gen`、持久化 `lang`、章节级 `dc.identifier`） |
| `GET /api/docs/{doc_id}/chapters/{slug}/events` | 只读章节 SSE 流 | 校验 `Sec-Fetch-Site != cross-site`，推送 `status` / `unlock` / `invalidate` / `gone`，附 `X-Accel-Buffering: no` |
| `POST /api/docs/{doc_id}/cursor` | 上报视口阅读游标 | 唯一驱动 `P0/P1` 游标抢占调度的入口（受同源/鉴权保护） |
| `POST /api/docs/{doc_id}/progress` | 保存阅读进度 | 持 `.state.lock` 原子更新 `progress` 与 `last_opened_at` |
| `POST /api/docs/{doc_id}/reparse` | 单页/单章换引擎或重解析 | 创建 `pinned` 任务；涉及终态页变更时递增 `render_gen` 并广播 `invalidate` |
| `GET /api/docs/{doc_id}/resolve-page` | 印刷/物理页码查询 | 返回匹配候选列表 `[{page, label, chapter_title, url}]` |
| `GET / POST /api/settings` | 工作台与引擎配置 | `base_url` 变更强制解绑旧密钥并重签隐私确认；密钥掩码回显 |
| `POST /api/settings/test-engine` | 远程引擎连通性测试 | 发送极小合成测试图；私有部署下默认拦截私网/回环/云元数据地址防 SSRF |
| `GET / POST /login` · `POST /logout` | 会话登录与吊销 | JSON 提交口令、限流校验、登出递增 `session_epoch` 服务端立即失效 |
| `GET /assets/{doc_id}/...` | 原页图与版本化裁图 | `pages/` 用 `immutable` 长缓存；裁图带 `?v=` 摘要避免强制重跑后读旧图 |

#### 2. 统一存储入口、一键启动器与非 Root 容器化

- **新增轻量核心依赖**：`pyproject.toml` 主依赖仅增补 **`platformdirs`**（采用 `request.stream()` 原生二进制上传与 JSON 登录，无需引入会预先缓冲整份超大表单的 `python-multipart`）；`dev` 依赖组增补 **`html5lib`** 供 HTML5 + MathML 规范级 DOM 同构测试使用。
- **全 CLI 子命令统一数据目录解析（`src/readweb/app/cli.py`）**：
  - `readweb`（默认一键启动工作台）、`readweb serve [--host 127.0.0.1] [--port 8000]` 与 `readweb parse` 共享**完全同一套** `resolve_store_root()` 优先级：显式 `--store` > `READWEB_STORE` 环境变量 > `platformdirs.user_data_dir("readweb")`，确保 CLI 导入与 Web 书架始终读写同一书库（开发期通过 `READWEB_STORE=local/store` 或 `--store local/store` 指向仓库本地目录）。
  - 回环监听下默认探测空闲端口并在 `startup` 后自动打开浏览器（`--no-open` 可关闭）。
- **容器化（`Dockerfile` + `.dockerignore`）**：
  - `python:3.12-slim` + `uv sync --frozen --no-dev --extra remote`，创建非特权用户 `USER readweb` 运行服务，数据卷挂载 `/data`（`READWEB_STORE=/data`），`.dockerignore` 严格排除 `local/`、`tmp/`、`.git/`、`.venv/`。

#### 3. 全模式纵深安全基线（回环模式 + 私有部署模式，`src/readweb/app/auth.py`）

1. **回环免登录模式下的防 DNS Rebinding 与防跨站盗刷**：
   - 使用 `ipaddress.ip_address` 判定监听地址是否为纯回环（或 `localhost`）。即便在回环免登录模式下：
     - **严格 `Host` 白名单**：仅放行 `127.0.0.1`、`localhost`、`[::1]`（含对应端口）；凡 `Host` 不在此列（阻断 DNS Rebinding），**或请求携带 `Forwarded` / `X-Forwarded-*` 反向代理头却未配置鉴权**（阻断本机 Nginx / Cloudflare Tunnel 误将免密服务裸奔暴露公网），一律拒绝（`403`）！
     - **固定白名单 `Origin` 校验**：所有 `POST / PUT / DELETE` 的 `Origin` 必须匹配上述固定受信任源白名单（而非盲目对比请求头中的 `Host`）；`GET /events` 拒绝 `Sec-Fetch-Site: cross-site`。
     - 全站响应头附加 `X-Frame-Options: DENY` 与 `Content-Security-Policy: frame-ancestors 'none'`。
2. **非回环 / 反代私有部署强制鉴权（Fail-Closed）**：
   - 当监听非回环地址（如 `0.0.0.0`）或配置了 `READWEB_PUBLIC_ORIGIN` 时，**强制要求**通过环境变量 `READWEB_AUTH_TOKEN` 或密钥文件 `READWEB_AUTH_TOKEN_FILE` 提供访问口令（**不设 `--auth-token` CLI 参数**，防止口令泄漏在系统进程列表 `ps` 中），缺失时直接拒绝启动。
   - **抗爆破会话机制**：使用 `<data_root>/.session_secret` 中的独立高熵随机密钥签署 `HttpOnly; SameSite=Lax`（HTTPS 或受信反代下 `Secure`）Cookie（内含过期时间与 `session_epoch`，登出即递增 `epoch` 吊销旧 Cookie），口令验证采用恒定时间哈希比较并配 IP/全局失败限流；针对 CLI/自动化调用同时支持 `Authorization: Bearer <token>`；反代场景下以显式配置的 `READWEB_PUBLIC_ORIGIN` 作为 CSRF 同源校验基准。

---

## 3. 分阶段交付任务清单与量化验收标准（Tasks）

- [x] **Task 1（M0）：按位置连续缺词检测、公平让锁索引、PDF 内链与持久化语种**
  - 在 `adapters/pdf/adapter.py` 实现 `InteractivePdfGate`（锁内显式关闭全部 PDFium 句柄 + `~15ms` 时间预算分批 + 前台等待优先挂起），改造 `textlayer.py`（升版 `VERSION = "3"`、强制校验原始 JSON `version` 键、逐页异常容错、持久化每章 `chapter_languages`、进程内 `Event` 就绪通知）。
  - 在 `pipeline/normalize.py` 实现按位置排除（覆盖 `ignored`、独立公式、插图、**裁图降级表格**、**`FallbackBlock`**）与同栏续行聚类的 `max_missing_run >= 4`（含 `>= 2` 个长度 `>= 3` 字母词过滤），升版 `normalize.VERSION = "8"`。
  - 新增 `adapters/pdf/links.py`：基于 `pypdfium2.raw`（含 `QuadPoints`、`/Dest` 与 `/A GoTo/URI`、`GetLocationInPage`）构建 `links.json`，在归一化与渲染层完成绑定及共享边界页 `/read/{doc_id}/@p{N}` 确定性路由。
  - 为全部裁图（含独立公式失败回退 `/block/{id}` 与 `held`）补齐 `width` / `height` 属性。
  - **量化验收标准**：
    - 合成单测：500 词双栏稠密页删去 5 词小标题或跨行折成 `3+3` 词的 6 词短句（整体 `recall > 0.98`），100% 检出 `max_missing_run >= 4`；裁图降级表格页、行内单字母数学变量页、页边竖排 arXiv 水印不误报。
    - **81 页真实样本回归硬门槛**：基于 `local/store/` 中 v1 四篇论文 81 页 `raw/` 重建 `textlayer.json` v3 并离线复算（0 次 API 请求），原 `78/81` 直读页中**新增误报告警不得超过 1 页**（所有新告警页逐一核对原页确认）。
    - 前台优先锁测试：1004 页 `TNoC` 后台构建 `textlayer.json` + `links.json` 期间并发发起 `page_image()`，前台单页光栅化 P95 延迟 `< 150ms`、无锁饥饿或 PDFium 析构崩溃。

- [x] **Task 2（M1a）：`assemble_slots` 未决区间槽位差分与单调性/同构属性验证**
  - 在 `renderer/flow.py` 与 `renderer/render.py` 实现纯只读 `load_ready_slice()`、按页多引擎上下文（`ns_by_page` / `ocr_by_page` / `?v=` 版本化裁图 URL）、零文本 `SegmentSlot`（`pNNNN:full` / `:head` / `:tail` / `:hold` 聚合槽）及服务端差分器。
  - **量化验收标准（`html5lib` 规范级 DOM 树验证，零网络依赖）**：
    - 构造覆盖“同一页首尾双扣留且中段定型、尾随浮动体后移、前导浮动体后移、纯浮动体整页桥接、连续 3 页单段扣留链、瞬态失败不释放 vs 终态失败释放、无 OCR 扫描页、页中共享章切分与匹配不到标题整页归新章、共享页内链 `/@p{N}`、同章多引擎 `page_overrides`”的综合合成章节，跑 50+ 种页面到达顺序：
      1. **逐步单调性断言**：对每一步 $S \to S'$，仅 `section.slice-placeholder[data-slot]` 被替换，此前已插入的所有 `Finalized` 节点在 `html5lib` DOM 树中的标签、属性、子节点与先后顺序 **100% 零改动**；
      2. **终态同构断言**：全部页面到达终态后的 `<article>` DOM 树与一次性冷渲染 `chapter_html()` 的 `<article>` DOM 树完全一致；
      3. **契约全步成立**：任意中间态的 `slice-placeholder` `textContent` 为空、`translate="no" notranslate` 覆盖率 100%、本章最终承载页的 `id="page-N"` 唯一不重复。

- [x] **Task 3（M1b）：世代化调度器、只读 SSE 对账、零跳动滚动锚定与阅读交互**
  - 实现 `pipeline/scheduler.py`：`P0` 启发式邻页排序、`P1/P2` 调度、`client_id` 游标任务与 `pinned` 文档任务分离、瞬态错误内存冷却（引擎级共享 `429` 闸门、不落盘不释放）与终态错误落盘、世代化 Singleflight（`force=True` 保留旧 `raw` 兜底、不在网络期间持 `FileLock`）、`CapacityLimiter(4)` 原页渲染限流与优雅关停。
  - 在 `app/web.py` 与 `static/reader.js` 落地只读 `/events`（先订阅 `dirty` 再读盘对账、动态重连采集 `[data-slot]`、后台标签页 5s 休眠断连、跨标签页 `invalidate` 提示条）、`overflow-anchor: none` + 惯性滚动避让 + 页内比例映射滚动锚定、`page-marker` 包络进度记忆、印刷/物理页码双向跳页及单页/单章重解析整章重载闭环。
  - **量化验收标准**：
    - 并发与竞态单测：模拟游标从 p10 跳至 p80 抢占、两页同毫秒完成差分合并、`force=True` 与在途旧任务并发提交不回写旧结果、断网瞬态失败不写 `raw/` 且恢复后无缝缝合、断线后客户端以最新 DOM `[data-slot]` 重连零漏页。
    - Chrome 158 滚动锚定实测：上方槽位解锁前后高度差为 581.25 px，视口参考节点纵向漂移 0.25 px，低于 2 px 门槛。

- [x] **Task 4（M2）：零门槛书架工作台、真流式导入、引擎设置、统一启动器与全模式安全**
  - 升级书架与目录页 UI：基于 `request.stream()` 的同文件系统真流式上传（中途 `413` 熔断、单次哈希 `os.replace` 入库）、封面缩略图、解析与阅读进度展示、“继续阅读”、墓碑式 `DELETE` 删书。
  - 实现 `core/config.py` 与引擎设置面板：密钥与 `base_url` 强绑定、`0600` 存储与掩码回显、首次远程隐私确认、未缓存页数预估、防 SSRF 连接测试。
  - 实现 `app/auth.py` 全模式防护（回环 `Host`/`Origin` 固定白名单、拒绝未鉴权 `Forwarded` 头、非回环强制环境变量/文件口令、独立 `.session_secret` 签名 Cookie + `session_epoch` 登出吊销 + 登录限流 + `Bearer` 支持）；统一 CLI 数据目录解析，补齐非 root `Dockerfile` 与 `.dockerignore`，并将新增核心模块（`config.py`、`scheduler.py` 协议与模型）纳入 `pyright` 严格检查。
  - **量化验收标准**：
    - 安全回归单测：回环模式下伪造 `Host: evil.com`（DNS Rebinding）、伪造 `X-Forwarded-For`、跨站 `Origin` `POST`、跨站 `Sec-Fetch-Site: cross-site` 连接 `/events` 全部返回 `403` 且零调度副作用；修改 `base_url` 不传新密钥时旧密钥 100% 清空；`0.0.0.0` 无口令启动非零退出；私有部署下 `test-engine` 请求 `127.0.0.1` / `169.254.169.254` 被拦截。
    - 上传与删书竞态单测：超限流在中途立即 `413` 断开且无残留临时文件；删书与在途解析并发执行后磁盘无孤儿目录。

- [x] **Task 5：双轨千页级实战与浏览器扩展端到端验收**
  - Chrome 为浏览器验收环境。Track A 已完成。Track B 使用 472 页 CC BY 4.0 教材复验了真实 OXR、同口径串并行对照和三种浏览器伴读工具。每页停留 24 秒时 8/8 到达即读。原定首段显著加速和仅凭语种就能稳定触发冷屏翻译的目标仍未达成。见 [v2 验收记录](spikes/v2-acceptance.md)。
  - **轨道 A：1004 页 `The-Nature-Of-Computation.pdf` 本地零上传全链路压测**（禁用远程引擎）：
    1. 浏览器拖拽导入 20MB / 1004 页 PDF：**流式入库 + `probe` 见目录 `< 2s`**；进入章节**首屏原页占位图可见 `< 500ms`**（后台 `textlayer` + `links` 同步构建不阻塞）；
    2. 验证前言罗马页码（`i..xviii`）与正文印刷页码双向跳页、共享章边界页内链 `/@p{N}` 跨章跳转准确；
    3. 在仅存于 `tests/` 的可控延迟回放夹具驱动下，对 TNoC 最大单章（约 80–110 页）执行快速滚动 50 页抢占、上方页渐进解锁滚动锚定、关闭重开进度恢复（误差 `< 1` 屏）。
  - **轨道 B：公开许可长文档（`local/` 下 `>= 200` 页公开教材或技术专著）+ `oxr-api` 真实渐进伴读验收**：
    1. 空库拖拽导入 → 完成首次远程隐私确认 → 随机跳入中间章节：实测真实 **`TTFR`**（验证 `max_concurrency >= 2` + `P0` 启发式排序显著优于 v1 串行基线），连续顺序阅读 8 页验证 `P1` 预读接近零等待；
    2. 开启**沉浸式翻译、Chrome 内置翻译与 Hypothesis** 边解锁边伴读：验证空缓存首屏持久化 `lang` 自动触发翻译、跨页缝合段按整句翻译、新解锁段落自动补译、**已插入批注在上方槽位解锁替换后仍能正常高亮与跨刷新重锚定**（及纯扫描无文本层样例动态补 `lang` 行为实测）；验证单页重解析触发整章重载且后台同章标签页收到非破坏性 `invalidate` 提示。
  - 产出：`docs/spikes/v2-acceptance.md`（仅记录耗时、吞吐、抢占、告警统计与结论，严禁提交任何受版权保护正文或大段原文）。

## 4. Task 5 结项与外部边界

两项原始性能与自动触发目标保留在上文。结项依据为双轨实测、可控行为通过、外部限制经对照确认，并向读者提供可用操作路径。

1. **免费 OXR 与 TTFR**。第 177 页首段独立闭合。真实并发 2 遇到 HTTP 429，目标页首段 11.297 s，v1 串行 4.458 s，未证实首段加速。本地固定延迟回放中，两页就绪由 10.424 s 缩到 5.325 s，首段同为 5.101 s。使用免费端点时可保留默认自适应降频，持续限流时将并发调为 1。需要多页并行时，选用已确认支持对应并发且符合文档隐私要求的端点。
2. **冷屏自动翻译**。沉浸式翻译仅配置英语语言规则时，零正文冷屏未自动启动。可仅为阅读站点设置自动翻译，或在正文出现后点击扩展浮球。Chrome 内置翻译在冷、暖屏均曾报告 `7: Translation Timeout`。超时后可在正文出现且服务可用时手动重试。已激活后两者均能自动补译 SSE 新段。阅读器不注入伪正文或改写已定型段落。
