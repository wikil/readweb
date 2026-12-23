# ReadWeb 多引擎远程 OCR 接入与重构方案

> **状态**：已完成（2026-12-16，Task 1–5 已实施并通过独立审核签收。二轮审核修复后 224 项离线测试全绿，81 页 OXR 回放零退化，DeepSeek 公开论文两页真实冒烟通过。工作台耗时截至 SSR 响应，浏览器实际绘制时间未测。验收记录见本地 `local/experiments/2026-12-15_deepseek-paddle-ocr.md`。）

所属纲领：[docs/design.md](design.md) ｜ 技术规范：[docs/tech-spec.md](tech-spec.md) ｜ 前置基线：[docs/v2-plan.md](v2-plan.md) · [v2 验收记录](spikes/v2-acceptance.md)

---

## 1. 背景与第一性结论

### 1.1 问题背景

v2 已跑通「导入即读 → 游标调度 → 跨页扣留差分 → SSE 实时解锁」的完整闭环，但实测暴露出两个现实瓶颈：

1. **免费 OXR 端点受限流与排队影响大**：并发低（1–2）、限流频繁，大书翻页等待时间波动大，难以作为唯一远程解析来源。
2. **远程引擎控制面被硬编码为 OXR 单例**：虽然内核层（`RawBlock`、分引擎存储、调度器）本身是引擎无关的，但配置模型（`config.py`）、注册表与连通性测试（`engines.py`）、设置接口（`web.py`）和前端设置弹窗（`library.html` / `workbench.js`）全部写死了单个 `oxr` 配置段，接入第二个远程 OCR 服务前必须先拆掉这层单例硬编码。

### 1.2 实测基线（2026-12-15，3 页公开 arXiv 论文）

在 **不改动 `src/` 一行代码** 的前提下，通过 ~100 行原型解码器将 DeepSeek OCR API 与 PaddleOCR-VL-1.8（AI Studio）的真实返回结果转换为 `RawBlock`，送入 ReadWeb 真实 `normalize()`（v8）并与已有 OXR 缓存基线对照（样本均为 `adapter.image()` 默认 2× 渲染的 `1224×1584` PNG：Attention p4、Attention p6、Swin Transformer p4）：

| 引擎 | 单页耗时 | 三页等权 Recall / Precision | Fallback | 费用与并发 | 适配结论 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **DeepSeek OCR** (`rich_layout_recognition`) | **2.30–4.45 s** | **99.11% / 100.00%** | 0 | 1.5 元 / 千页；15 并发 | **本期优先接入**：速度、稳定度、精度和成本均高度契合按视口即开即读 |
| **PaddleOCR-VL-1.8** (`api/v2/ocr/jobs`) | **43.4–261.0 s**（含排队） | **98.64% / 98.93%** | 1 | AI Studio 免费池排队 | **本期不作为交互引擎**：JSON 结构最规整，但免费异步队列排队过长；留待自托管同步 GPU 服务或离线批处理场景 |
| **OXR API**（已有缓存离线重跑） | 实测基线 | **99.17% / 99.66%** | 0 | 免费但限流严格 | **继续保留**：作为免 Key 体验与基线对照 |

### 1.3 第一性架构判断：内核不重做，只重构外围控制面

按第一性原理拆解，ReadWeb 的核心边界只有一条：**「插件层把单页视觉信息转为带归一化 `bbox` 的语义块（`RawBlock`）」** 与 **「阅读器内核做归一化、文本层校验、缓存隔离、游标调度与流式渲染」**。

此次实测验证了内核层抽象无需推倒重做：
- **中间契约稳定**（`core/models.py`、`adapters/pdf/plugin_base.py`）：无论是文本标记流（DeepSeek）还是结构化 JSON（Paddle），都能干净映射到 `RawBlock` / `PageResult`。
- **多引擎存储天然隔离**（`core/store.py`）：`engines/{name}@{compat}-{hash[:8]}/` 与 `page_overrides` 原生支持同书多引擎共存与单页切换。
- **调度器引擎无关**（`pipeline/scheduler.py`）：按 `EngineSpec` 和 `namespace` 独立执行并发配额、退避、恢复、熔断和原子落盘，无任何 OXR 硬编码。

真正需要重构和补齐的是两类工作：
1. **外围控制面解耦（必做）**：将 `AppConfig`、`EngineRegistry`、SSRF 校验、`test_connection()`、`/api/settings` 与前端设置弹窗从“OXR 单例”演进为“多 Provider 注册驱动”。
2. **跨引擎实测暴露的 3 个边界缺口（轻量补齐）**：通用行内数学定界符规范化、计费型长连接远程请求的生命周期与取消语义、并排子图共享总图注的几何归并。

---

## 2. 目标与非目标

### 本期目标

1. **多远程引擎控制面抽象**：支持同时配置多个远程 OCR 引擎，用户可自由指定默认引擎，并在阅读页按单页/单章切换引擎。
2. **无损配置迁移**：自动兼容现有 `config.json` 中的 `oxr` 字段，不丢失已有 `base_url`、`api_key` 和隐私确认时间。
3. **正式接入 `deepseek-ocr` 插件**：完整支持同步（CLI）与异步（Web 调度器）、错误分类（含 HTTP 200 内嵌 error）、截断检测与连通性测试。
4. **修复实测暴露的共性解析缺口**：统一行内公式方言处理与并排子图图注归并，提升所有引擎（含 OXR 与未来 VLM 引擎）的渲染质量。

### 非目标（本期不做）

- **不接入 AI Studio 免费异步队列型 `paddleocr-vl`**：43–261 秒排队与「渐进式即开即读」定位冲突；但架构不锁死同步模式，未来接入自托管同步 PaddleOCR-VL 仅需新增单文件插件。
- **不改变 `Slice` / `DocumentMeta` / `Store` 目录结构**：已有 OXR 缓存继续有效，无需重新解析。
- **不涉及本地 `Docling` 权重部署与多格式（EPUB/HTML/DOCX）适配器**（仍归 v3 规划）。

---

## 3. 架构演进设计

### 3.1 通用 SSRF 防护与公网目标解析

当前 `app/engines.py` 的 `request_target(base_url, private)` 硬编码拼接了 `/parse/sync`。应拆分为协议无关的公网地址解析器（可置于 `adapters/pdf/http_guard.py` 或 `app/remote_http.py`）：

```python
type RequestTarget = tuple[
    str, dict[str, str], dict[str, str]
]  # (pinned_url, headers, extensions)


def resolve_public_url(url: str, *, private: bool) -> RequestTarget:
    """
    private=False: 直接返回 (url, {}, {})
    private=True : 校验 HTTP(S) scheme 与公网单播 IP（沿用现有 IPv4/IPv6/NAT64/mapped 拦截），
                   将连接目标 pin 到已校验 IP，同时保留 Host 头与 TLS sni_hostname。
    """
```

约束：
- 所有远程插件统一使用 `resolve_public_url(full_endpoint_url, private=...)`，调用时固定 `trust_env=False` 与 `follow_redirects=False`（防止通过 302 绕过公网校验访问内网）。
- 未来接入异步下载型引擎（如 Paddle 返回的 `resultUrl.jsonUrl`）时，二次下载 URL 同样直接复用该函数。

### 3.2 统一引擎描述与注册表（`ProviderDescriptor` + `EngineRegistry`）

当前引擎列表分散在 `engines.py`（`ENGINE_NAMES` + `if/elif` 分支）、`cli.py`（`choices=[...]`）和前端模板中。重构为单一数据源：

```python
@dataclass(frozen=True)
class RemoteProviderSpec:
    id: str  # 如 "oxr-api" / "deepseek-ocr"
    label: str  # 显示名称，如 "OXR API" / "DeepSeek OCR"
    default_base_url: str
    requires_api_key: bool  # OXR 为 False（免费端点免 Key）；DeepSeek 为 True
    default_concurrency: int  # OXR: 2；DeepSeek: 4
    max_concurrency_limit: int  # OXR: 4；DeepSeek: 12（账号上限 15，留余量）
    privacy_summary: str  # 设置页展示的数据去向与计费提示
    build: Callable[[RemoteEngineConfig, UrlResolver | None], PdfParserPlugin]
```

改造效果：
- `EngineRegistry.resolve(directory, requested)` 遍历注册表构建 `EngineSpec`，不再手写引擎名 `if/elif`；
- `EngineRegistry.available(directory)` 自动暴露所有已启用且满足前置条件（依赖已安装、已确认隐私、若 `requires_api_key=True` 则已填密钥）的引擎，阅读页的「切换引擎」下拉菜单自动生效；
- `cli.py` 的 `--engine` 选项直接引用注册表（本地 + 远程）。

### 3.3 多引擎配置模型与无损迁移（`core/config.py`）

将 `AppConfig` 从单 `oxr` 字段升级为按引擎 ID 索引的字典，同时保持旧 `config.json` 零感知迁移：

```python
class RemoteEngineConfig(BaseModel):
    enabled: bool = False
    privacy_acknowledged_at: datetime | None = None
    base_url: str
    api_key: str | None = Field(default=None, repr=False)
    max_concurrency: int = Field(default=2, ge=1, le=12)
    allow_background_p2: bool = False
    options: dict[str, str | bool | int] = Field(default_factory=dict)

    def dispatch_identity(
        self,
    ) -> tuple[str, str | None, bool, bool, tuple[tuple[str, object], ...]]: ...


class AppConfig(BaseModel):
    schema_version: int = 2
    default_engine: str = "oxr-api"
    remotes: dict[str, RemoteEngineConfig] = Field(default_factory=dict)
```

关键契约（完整继承 v2 安全基线）：
1. **旧配置无损迁移**：读取 `config.json` 时若发现顶层存在 `oxr` 且无 `remotes`，自动映射为 `remotes["oxr-api"]`；首次保存时以 v2 格式原子写回（维持 `0600` 权限与 `.config.lock`）。
2. **凭据与 origin 强绑定**：每个远程引擎独立维护自己的 `base_url`、`api_key` 和 `privacy_acknowledged_at`；修改某一引擎的 `origin` 时，仅清空该引擎的 `api_key` 与 `privacy_acknowledged_at`，不影响其他已配置引擎。
3. **Provider 级并发上限校验**：保存设置时按 `RemoteProviderSpec.max_concurrency_limit` 校验 `max_concurrency`（如 OXR 限制 `1–4`，DeepSeek 允许 `1–12`）。
4. **调度器全局远程并发池适配**：`pipeline/scheduler.py` 中全局远程并发上限（当前硬编码 `len(others) < 8` 与 `remote_pool max_workers=8`）提升至 `16`，避免高并发引擎（如 DeepSeek 设 8–12 并发）被全局池卡死。

### 3.4 插件协议与远程客户端生命周期（`plugin_base.py` & `scheduler.py`）

对 `PdfParserPlugin` / `BasePdfParser` 做最小增量扩展，不破坏 `DoclingParser`：

1. **收纳可选异步与探活接口**：
   - `async def parse_async(self, pdf_path: Path, page_num: int) -> PageResult`（可选；存在时调度器优先走异步路径）；
   - `def test_connection(self) -> tuple[bool, str]`（下沉到各插件自身实现，由插件决定请求格式与成功判定；`app/engines.py` 不再懂任何具体 OCR 协议）。
2. **连接复用**：远程插件可在异步执行期间按需复用连接池或保持轻量无状态设计（若每次 `EngineRegistry.resolve` 创建新实例，可由注册表按 `dispatch_identity()` 缓存只读插件实例并在配置变更时关闭释放，避免每页重复 TLS 握手）。
3. **计费型请求取消语义（保护已付费识别结果）**：
   - DeepSeek 官方明确「文件上传完成后客户端断开不会取消识别且照常计费」。
   - 核查现有 `CursorScheduler._clear_cursor()` 与 `_execute()`（[scheduler.py](file:///Users/joshua/study/read/src/readweb/pipeline/scheduler.py#L206-L217)、[L576-L589](file:///Users/joshua/study/read/src/readweb/pipeline/scheduler.py#L576-L589)）：当前用户翻走或断开 SSE 时，调度器只会移除 `pending` 队列，**不会取消已发出（`active`）的异步任务**，且拿到 `raw` 后即使已无 `owners` 仍会继续归一化并原子落盘 `raw/` 与 `slices/`。
   - 这一语义天然契合计费型 API，需在回归测试中**显式锁定为不变量**，防止后续改动误在游标离开时 `task.cancel()` 已发出的远程请求（仅在删书 `delete()` 或修改引擎设置 `revoke_remote_jobs()` 时取消）。

---

## 4. `deepseek-ocr` 插件规格

新增文件：`src/readweb/adapters/pdf/plugins/deepseek_ocr.py`

### 4.1 引擎元信息与请求构造

- **EngineInfo**：
  - `name = "deepseek-ocr"`
  - `version = "1"`，`compat_version = "1"`
  - `config_hash = sha256(f"{base_url}|rich_layout_recognition|png2|v1").hexdigest()`
  - `remote = True`，`supports_ocr = True`
  - `privacy_notice`：「所选页面图像将发送到 `{base_url}`（DeepSeek OCR API，官方按成功页数计费 1.5 元/千页；文件不存入 Files API、不用于对话模型）。」
- **请求构造**：
  - 端点：`POST {base_url.rstrip('/')}/v1/tools/ocr`（默认 `base_url = "https://api.deepseek.com"`）
  - Header：`Authorization: Bearer {api_key}`
  - Body（`multipart/form-data`，**严禁附带额外字段，否则 400**）：
    - `purpose`: `"rich_layout_recognition"`
    - `file`: `("page.png", png_bytes, "image/png")`（使用 `adapter.image(pdf_path, page_num)` 默认 2× 可见画布渲染）
  - 超时：`httpx.Timeout(190.0, connect=10.0)`（官方总时长上限 180s，服务端识别期间持续发换行符保活，`httpx` 默认读响应体可正常解析前导空白）。

### 4.2 响应解析与错误分类

1. **HTTP 层错误**：
   - `401 / 402 / 403` → `error_kind = "config"`（触发引擎级配置错误与 30s 冷却提示，如 Key 无效或余额不足）；
   - `429` → `error_kind = "rate_limited"`（解析 `Retry-After`，触发退避与并发恢复）；
   - `408 / 500 / 503 / 504` / `httpx.TransportError` → `error_kind = "transient"`；
   - `400 / 413` → `error_kind = "fatal"`。
2. **HTTP 200 内嵌 `error` 对象检查（关键！）**：
   - 必须先判断 `isinstance(data, dict) and "error" in data`：
     - `temporarily unavailable` / `Internal Server Error` / `gateway_timeout_error` / `did not finish` → `error_kind = "transient"`（不写入 `raw/`，允许退避或手动重试）；
     - 其余（密码保护、格式不支持、超页/超大等）→ `error_kind = "fatal"`。
3. **截断检查**：
   - 取唯一元素 `page = data["pages"][0]`；
   - 若 `page.get("finish_reason") != "stop"`（如 `"length"`）：返回 `PageResult(status="failed", error="OCR output truncated (finish_reason=length)", error_kind="fatal")`——宁可显式失败并引导看原页，绝不静默丢掉页尾段落。
4. **标记流切分与坐标归一化**：
   - 匹配 `<[｜|]ref[｜|]>([^<]+)<[｜|]/ref[｜|]><[｜|]box[｜|]>(\[\[.*?\]\])<[｜|]/box[｜|]>`（兼容全角 U+FF5C 与半角 `|`）。
   - 若存在标记但首尾存在非空无框残留文本，或某块无合法 `bbox`：按 ReadWeb 零静默丢失原则，插入全页 `RawBlock(label=L.UNKNOWN, bbox=(0.0, 0.0, 1.0, 1.0))` 触发安全裁图兜底。
   - 若一个 `<｜box｜>` 含多个框（`[[x1,y1,x2,y2], ...]`），取外接包络框并按 `/ 1000.0` 归一化后 clamp 至 `[0.0, 1.0]`。
5. **标签映射表**（覆盖实测 9 类与常见变体，未命中落 `L.UNKNOWN`）：

| DeepSeek `ref` 原生标签 | `RawLabel` | 说明 |
| :--- | :--- | :--- |
| `text` | `TEXT` | 行内公式规范化后交 `split_math()` |
| `title` | `TITLE` | `level_hint=None`，交核心 TOC 校正 |
| `sub_title` / `section_header` | `SECTION_HEADER` | 同上 |
| `image` / `figure` | `PICTURE` | 忽略内容，由核心按 `bbox` 本地裁图 |
| `image_caption` / `table_caption` | `CAPTION` | 交核心图注归并 |
| `table` | `TABLE` | HTML 表格内 `<eq>...</eq>` 先转 `$...$` 后写入 `table_html` |
| `equation` / `formula` | `FORMULA` | 去 `\[...\]` / `$$...$$` 外壳，收紧 `\tag {n}`，写入 `latex` |
| `code` | `CODE` | 写入 `code_text` |
| `list_item` | `LIST_ITEM` | 行内规范化后交 `split_math()` |
| `page_footnote` / `footnote` | `FOOTNOTE` | 保留脚注语义 |
| `page_header` | `PAGE_HEADER` | 交核心重复行模式校验过滤 |
| `page_footer` / `page_number` | `PAGE_FOOTER` | 同上 |
| `reference` | `REFERENCE` | 避免参考文献页落入 `UNKNOWN` |
| 其他未知标签 | `UNKNOWN` | 由核心降级为 `FallbackBlock` 裁图 |

6. **`provenance` 记录**：记录 `engine_version`、`purpose`、`request_id`（`data["id"]`）以及 `input_tokens` / `output_tokens`（便于排查与成本审计）。
7. **`test_connection()`**：生成一张 `128×80` 的极简白底黑字测试 PNG（与 OXR 探活类似）调用一次 `/v1/tools/ocr` 验证 Key、余额与公网连通性；UI 按钮旁注明「测试连接将消耗 1 页识别配额（约 ¥0.0015）」。

---

## 5. 跨引擎共性边界补齐（核心层 2 处小改）

### 5.1 统一行内数学方言规范化（`src/readweb/core/inline.py`）

本次实测发现：DeepSeek 在同一论文中混用 `\(...\)` / `$...$` / `<eq>...</eq>`，Paddle 在 `$ d_k $` 内侧带空格，直接传入现有 `split_math()`（[inline.py](file:///Users/joshua/study/read/src/readweb/core/inline.py#L45-L79) 第 68 行强制 `latex == latex.strip()` 且只认 `$`）会导致 **A4 整页行内公式识别为 0**。

改进方案：
- 在 `core/inline.py` 新增公共函数 `normalize_math_delimiters(text: str, *, convert_eq_tags: bool = False) -> str`（供所有 OCR 插件按需调用，不破坏 `split_math()` 自身的货币安全边界）：
  1. `convert_eq_tags=True` 时，将 `<eq>...</eq>` 转为 `$...$`（并去除内侧空白）；
  2. 将非转义 `\(...\)` 转为 `$...$`（去除内侧空白）；
  3. 对 `$ ... $` 形式，仅在满足**非货币模式、无双换行 `\n\n`、内部非空**时收紧内侧空白为 `$...$`；
- 同时提供公共 `strip_display_math(text: str) -> str`：剥离 `\[...\]`、`$$...$$` 外壳，并将 `\tag\s+\{` 收紧为 `\tag{`（便于 `normalize.py` 的 `_EQ_TAG_RE` 正确提取公式编号）。
- 必须补齐针对货币文本（如 `"$5 and $10"`, `"costs $ 5 or $ 10"`）的负面单测，确保不产生误判。

### 5.2 并排子图共享下方总图注归并（`src/readweb/pipeline/normalize.py`）

当前 `normalize.py`（[L743-L769](file:///Users/joshua/study/read/src/readweb/pipeline/normalize.py#L743-L769)）把连续的 `CAPTION` 块全部挂给紧邻的单个 `FigureBlock`/`TableBlock`。当 VLM（如 DeepSeek 在 Attention p4）将双子图拆成 `[Figure_L, Caption_L, Caption_R, Figure_R, Main_Caption]` 或 `[Figure_L, Figure_R, Caption_L, Caption_R, Main_Caption]` 时，会出现子标题错挂和总图注单挂。

改进方案（纯几何通用规则，对所有引擎生效）：
1. 识别同一页面内相邻且**垂直投影高度重叠（`IoU_y >= 0.4`）、水平不重叠**的并排 `FigureBlock` 组；
2. 对位于该图组下方（或之间）的相邻 `CAPTION` 块：
   - 若某 `CAPTION` 的水平中心落在某一子图的 `x` 区间内且宽度明显小于整组宽度（子图标题），优先归属该对应子图；
   - 若某 `CAPTION` 水平跨度覆盖多个子图（共享总图注，如 `Figure 2: (left) ... (right) ...`），归属到最后一张子图（或在多子图结束后作为共享图注展示，避免挂到左图导致阅读割裂）；
3. 升级 `normalize.VERSION`（`8 → 9`），并用现有 81 页 OXR 缓存与本次 3 页实测样本做离线回归，确认零退化。

---

## 6. Web 设置面板、API 与 CLI 变更

### 6.1 设置接口（`/api/settings`）

- **`GET /api/settings`**：返回：
  ```json
  {
    "default_engine": "deepseek-ocr",
    "providers": [
      {
        "id": "oxr-api",
        "label": "OXR API",
        "requires_api_key": false,
        "max_concurrency_limit": 4,
        "privacy_summary": "...",
        "settings": { "enabled": true, "base_url": "...", "has_api_key": false, "api_key_tail": "", "max_concurrency": 2, "allow_background_p2": false, "privacy_acknowledged_at": "..." }
      },
      {
        "id": "deepseek-ocr",
        "label": "DeepSeek OCR",
        "requires_api_key": true,
        "max_concurrency_limit": 12,
        "privacy_summary": "...",
        "settings": { "...": "..." }
      }
    ]
  }
  ```
- **`POST /api/settings`**：支持更新 `default_engine` 以及指定 `provider` 的配置（保持原 `mutations` 串行锁、按需 `revoke_remote_jobs(old_ns)`、`set_remote_capacity(new_ns, cap)` 与跨书 `render_gen` 通知逻辑）。
- **`POST /api/settings/test-engine`**：接受 `{"provider": "deepseek-ocr"}`（缺省兼容 `default_engine`），校验私有模式公网地址后调用对应插件的 `test_connection()`。

### 6.2 前端设置弹窗（`library.html` + `workbench.js`）

> **说明**：本节描述的双下拉设置弹窗交互已被 [docs/ui-ux-redesign-plan.md](ui-ux-redesign-plan.md) 中的统一卡片式「识别服务」对话框（`_engine_dialog.html` + `engine_settings.mjs`）取代，仅供历史溯源。

继续保持零构建框架、原生 `<dialog>` + Vanilla JS：
- 弹窗顶部增加「默认解析引擎」下拉框（列出已启用引擎 + 本地可用引擎）；
- 远程引擎配置区增加「服务提供方」选择器（`OXR API` / `DeepSeek OCR`），切换时动态填充对应 Provider 的配置、默认 URL、并发上限、密钥必填状态与隐私/计费说明；
- 「保存」与「测试连接」作用于当前选中的 Provider，保留 v2 的 origin 变更二次隐私确认提示与已停止任务数提示。

### 6.3 CLI 入口（`app/cli.py`）

- `readweb parse --engine` 自动支持 `deepseek-ocr`（以及注册表中所有引擎）；
- `deepseek-ocr` 读取环境变量 `DEEPSEEK_API_KEY` 与可选 `READWEB_DEEPSEEK_BASE_URL`（默认 `https://api.deepseek.com`）；若未设 Key 则友好报错退出。

---

## 7. 实施任务拆解与验收标准

| 阶段 | 任务范围 | 关键产出与验证 |
| :--- | :--- | :--- |
| **Task 1** | 通用 SSRF 校验 + 多引擎配置模型与迁移 | 抽离 `resolve_public_url()`；`AppConfig` 升级并兼容旧 `oxr` 配置；覆盖 origin 变更重置密钥/隐私、私有模式防 SSRF 单元测试 |
| **Task 2** | `RemoteProviderSpec` / `EngineRegistry` 重构 + Web 设置面板与 API | 消除 `engines.py`/`web.py`/`cli.py` 的 OXR 单例硬编码；前端可独立配置与测试多个远程引擎；v2 既有测试全绿 |
| **Task 3** | `inline.py` 公式方言规范化 + `normalize.py` 并排子图图注归并 | 补齐货币防误伤测试、并排双子图回归测试；对 `local/store` 已有 OXR 缓存做离线回归确认无退化 |
| **Task 4** | 实现 `deepseek-ocr` 插件与契约测试 | 完整实现 `DeepSeekOcrParser`（同步+异步+探活+全量错误映射）；基于脱敏夹具的离线契约测试（含 200 内嵌 error、`finish_reason=length`、全角/半角标记、表格 `<eq>`、并发取消不丢结果） |
| **Task 5** | 真实端到端抽样验收与实验归档 | 在 Web 工作台实测 `deepseek-ocr` 与 `oxr-api` 切换、首屏解锁耗时与公式质量；按 `AGENTS.md` 规范将评测报告沉淀至 `local/experiments/` |

---

## 8. 已确认决策

1. **DeepSeek 连接测试策略（已确认：接受）**：点击「测试连接」时发一张 `128×80` 极简 PNG 验证鉴权、余额与公网连通性，在 UI 明确提示消耗 1 页配额（约 ¥0.0015）。
2. **PaddleOCR-VL 的后续定位（已确认：留待扩展）**：本期确保多引擎架构与通用公网 SSRF 校验扩展位干净，暂不合入 AI Studio 免费异步队列实现；后续有自托管同步 GPU 端点或后台批处理需求时按同一契约新增插件。
3. **实验记录归档（已确认：归档）**：本次实测记录已归档至 `local/experiments/2026-12-15_deepseek-paddle-ocr.md`（不纳入 Git）。
