<h1 align="center">ReadWeb</h1>

<p align="center">
  把 PDF 论文、长篇教材和电子书变成<strong>纯净、可随读解锁的流式网页</strong> —— 开箱适配沉浸式翻译、划词查词、原页并排对照与开放笔记。
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <img src="docs/assets/demo.gif" alt="ReadWeb 演示：新版书架、原页秒开预览、随读 SSE 渐进解锁为流式网页与原生 MathML 公式，以及右侧高清原页并排对照与公式精确框选" width="900">
</p>

<p align="center">
  <sub>新版书架打开 PDF → <strong>原页图秒开</strong>，不等待整书解析 → <strong>随读渐进解锁</strong>为流式正文与原生 MathML 公式 → 一键打开<strong>右侧原页对照</strong>精确框选公式</sub>
</p>

---

## 核心特性

- **即开即读，随读解锁**：把 PDF 拖到书架窗口任意位置即可秒出目录与原页预览；单章论文直进正文，多章书籍打开概览目录页。读到哪页就优先解析哪页，通过 SSE 原地替换为流式正文，翻看千页教材也无需干等。
- **原汁原味的数学与排版**：行内与独立公式渲染为标准原生 MathML，跨页段落自动缝合，插图与表格高清保留，内置文本层双向完整性检查，可疑遗漏自动提示。
- **原 PDF 并排对照与双向联动**：点击顶栏「原页」（快捷键 `P`）展开右侧可调宽的高清原页连续对照栏，支持缩放与深色模式自动夜间反相。对照栏自动跟随正文阅读位置；支持 **`Alt+点击`**、公式旁 **`看原页`**、**`Shift+P`** 或划词工具条 **`原页`**（译文选区同样可用）定位原页，也支持直接点击原页任意位置反查对应正文或优先触发未解析页识别。
- **悬浮目录与零侵入开放笔记**：统一的左侧阅读栏（`☰`，快捷键 `T`，宽屏停靠 / 窄屏抽屉）集成「目录（本章大纲 / 全书目录）」与「笔记」。高亮基于浏览器原生 CSS Custom Highlight API，对正文 DOM **零侵入**，引文自动保留 LaTeX 公式源码，支持开放 **JSON** 无损迁移与 **Markdown** 导出。
- **借力浏览器生态，不造封闭轮子**：不自建翻译、词典或封闭笔记系统；输出标准语义 DOM，自带章节语种标注、公式/代码 `translate="no"` 保护、零文本页码锚点与章节级 `dc.identifier`，开箱友好适配沉浸式翻译、划词词典、Hypothesis 批注与侧边栏 AI 伴读。
- **多引擎识别，隐私与费用透明**：书架顶栏提供识别服务状态胶囊与快捷切换菜单，阅读页也可原位弹出卡片式服务设置——内置免费免密钥的 **`免费云端识别 (OXR)`**（卡片正面明示服务方可能将页面用于改进模型）、高速按页计费的 **DeepSeek OCR**，并保留本地 Docling 扩展接口。外发页面前须经用户明示确认，多引擎缓存互不污染，支持单书/单页灵活切换。

## 双语翻译插件与深色模式

<p align="center">
  <img src="docs/assets/demo-bilingual-dark.gif" alt="ReadWeb 搭配沉浸式翻译实时双语阅读、保持行内与独立 MathML 公式完好无损、切换柔墨深色模式并联动右侧原页夜间反相" width="900">
</p>

<p align="center">
  <sub>直接搭配<strong>沉浸式翻译</strong>实时双语阅读（行内与独立 MathML 公式完好无损）→ 通过 <code>Aa</code> 切换<strong>柔墨深色模式</strong> → 并排对照<strong>原页夜间反相</strong>与公式框选</sub>
</p>

## 深度阅读工作台

### 悬浮目录、零侵入高亮与开放笔记

<p align="center">
  <img src="docs/assets/demo-workbench.gif" alt="ReadWeb 深度阅读演示：左侧悬浮目录、划词零侵入高亮与含 LaTeX 引文的笔记记录、Aa 外观面板切换柔墨深色模式，以及右侧原页自动夜间反相" width="900">
</p>

<p align="center">
  <sub>选中含行内公式的正文<strong>零侵入高亮与写笔记</strong>（引文自动保留 LaTeX）→ 在左侧<strong>悬浮目录/笔记栏</strong>随时回顾与导出 → 通过 <strong><code>Aa</code></strong> 面板自由调节主题、字号与行宽</sub>
</p>

### 超宽屏三栏精读 & 卡片式识别服务设置

<table>
  <tr>
    <td width="54%" align="center">
      <img src="docs/assets/triple-pane.png" alt="ReadWeb 超宽屏三栏工作台：左侧停靠笔记栏、中间流式 MathML 正文与高亮、右侧高清原页并排对照并框选公式" width="100%">
      <br>
      <sub><strong>超宽屏三栏工作台</strong>：左栏目录/笔记 + 中栏流式 MathML 与零侵入高亮 + 右栏高清原页并排框选对照</sub>
    </td>
    <td width="46%" align="center">
      <img src="docs/assets/shelf-services.png" alt="ReadWeb 新版书架与卡片式识别服务对话框，清晰展示免费云端识别 OXR 与 DeepSeek OCR 的隐私与计费说明" width="100%">
      <br>
      <sub><strong>卡片式识别服务</strong>：隐私去向与按页计费正面明示，书架顶栏支持已就绪服务一键切换</sub>
    </td>
  </tr>
</table>

## 快速开始

### 本机启动（推荐）

需要 Python 3.12 与 [uv](https://docs.astral.sh/uv/)：

```sh
git clone https://github.com/wikil/readweb.git
cd readweb
uv run readweb
```

启动后会自动打开本机 Web 工作台（默认 `http://127.0.0.1:8000`）：

1. **导入 PDF**：把一个或多个 PDF 拖到书架窗口任意位置（或点击 **`+ 导入 PDF`**），秒出目录与原页预览。单章论文直接进入正文阅读，多章书籍进入概览目录页。
2. **开启识别服务**：点击顶栏显眼的**识别服务状态胶囊**（书架端打开**快捷切换下拉菜单**，已就绪服务支持一键切换默认，底部可进「配置与管理识别服务…」；阅读页直接原位弹出卡片对话框）——可选择 **`免费云端识别 (OXR)`**（免费免密钥，卡片正面明示服务方可能将页面用于改进模型）或 **DeepSeek OCR**（按页计费，需填 API 密钥）一步「同意并开启」。
3. **开始阅读**：未解析页先显示原页图，随当前视口自动解锁为流式网页。在单层吸顶阅读顶栏中可以：
   - 开关**目录与笔记侧栏**（`☰`，`T`），划词即可创建零侵入高亮或写笔记并导出 Markdown / JSON；
   - 点击**当前页码**（`G`）自动匹配书中页码或 PDF 物理页快速跳页；
   - 开关**右侧原页对照分栏**（`原页`，`P`），通过 `Shift+P` / `Alt+点击` / 公式旁 `看原页` 精确定位原页；
   - 在 **`Aa`** 面板中切换主题（跟随系统 / 暖纸 / 柔墨）、字号与行宽；
   - 在 **`⋯`** 菜单中按页/按章重新识别、换服务或切换本书后续使用的服务（操作前明示页数与预估费用），按 `?` 查看全部快捷键，并通过章末上一章 / 下一章导航连续阅读。

> 默认数据目录位于系统应用数据路径，可通过 `--store <目录>` 或环境变量 `READWEB_STORE` 自定义；`uv run readweb serve --port 8765 --no-open` 可指定端口并关闭自动打开浏览器。

<details>
<summary>Docker 私有部署</summary>

非回环地址或配置公网 Origin 时会自动启用私有部署保护，要求设置访问令牌 `READWEB_AUTH_TOKEN`（或 `READWEB_AUTH_TOKEN_FILE`）：

```sh
docker build -t readweb .
docker run -d -p 8000:8000 -v readweb-data:/data \
  -e READWEB_AUTH_TOKEN="replace-with-strong-token" \
  readweb
```

若部署在反向代理后，请额外设置 `READWEB_PUBLIC_ORIGIN=https://your-domain.example`。

</details>

<details>
<summary>CLI 批量解析（可选）</summary>

适合离线预解析指定页码或章节后再启动工作台：

```sh
uv run readweb parse path/to/paper.pdf --engine oxr-api --pages 1-5
uv run readweb serve
```

- `--pages 1-5` 指定物理页范围，`--chapter 3` 或 `--chapter <slug>` 指定章节；省略两者时解析第一章。
- 失败页可加 `--retry-failed` 重试；自定义端点支持环境变量 `READWEB_OXR_BASE_URL` / `READWEB_OXR_API_KEY`，也可指定 `--engine deepseek-ocr`。
- 本地 Docling 候选适配器位于可选依赖组 `local`（暂缓选型）。

</details>

## 开发验证

```sh
uv run pytest
uv run ruff check src tests
uv run pyright
```

架构与工程设计文档见 [`docs/`](docs/) 目录。

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
