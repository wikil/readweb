<h1 align="center">ReadWeb</h1>

<p align="center">
  把 PDF 论文、长篇教材和电子书变成<strong>纯净、可随读解锁的流式网页</strong> —— 打开浏览器即可直接搭配沉浸式翻译、划词查词、批注高亮与 AI 伴读。
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <img src="docs/assets/demo.gif" alt="ReadWeb 演示：书架导入、原页即开即读、随读渐进解锁为流式网页与原生 MathML 公式，并支持一键核对原式" width="880">
</p>

<p align="center">
  <sub>书架打开 PDF → <strong>原页图秒开</strong>，不等待整书解析 → <strong>随读渐进解锁</strong>为流式网页与原生 MathML 公式 → 点击「核对原式」<strong>高亮对照原页</strong></sub>
</p>

---

## 核心特性

- **即开即读，随读解锁**：拖入 PDF 秒出目录与原页图；读到哪页就优先解析哪页，通过 SSE 原地替换为流式正文，翻看千页教材也无需干等。
- **原汁原味的数学与排版**：行内与独立公式渲染为标准原生 MathML，跨页段落自动缝合，插图与表格高清保留，支持印刷页码 / PDF 物理页双向跳页与深浅色主题自动切换。
- **借力浏览器生态，不造封闭轮子**：不自建翻译、词典或封闭笔记系统；输出标准语义 DOM，自带章节语种标注以及公式/代码 `translate="no"` 保护，开箱友好适配沉浸式翻译、划词词典、Hypothesis 批注与侧边栏 AI 伴读。
- **随时核对原文**：点击任意页码角标或公式旁的「核对原式」，立即弹出 PDF 原页并框选定位原位置；内置文本层完整性检查，可疑遗漏自动提示。
- **引擎可插拔，隐私可控**：工作台内可配置远程解析服务（默认提供 OXR API 配置项，需显式勾选隐私确认才会发出页图），底层解析接口解耦，方便接入本地模型或自建服务。

## 双语翻译插件与深色模式

<p align="center">
  <img src="docs/assets/demo-bilingual-dark.gif" alt="ReadWeb 搭配沉浸式翻译进行双语对照阅读、保持原生 MathML 公式完整，并自适应切换深色模式" width="880">
</p>

<p align="center">
  <sub>直接搭配<strong>沉浸式翻译</strong>双语阅读（行内与独立 MathML 公式完好无损）+ 自适应<strong>深色模式</strong>（<code>prefers-color-scheme: dark</code>）</sub>
</p>

## 快速开始

### 本机启动（推荐）

需要 Python 3.12 与 [uv](https://docs.astral.sh/uv/)：

```sh
git clone https://github.com/wikil/readweb.git
cd readweb
uv run readweb
```

启动后会自动打开本机 Web 工作台（默认 `http://127.0.0.1:8000`）：

1. **导入 PDF**：直接把 PDF 拖进书架，秒开目录与原页。
2. **启用解析引擎**：点击右上角「引擎设置」，配置并勾选隐私确认后保存（可先「测试连接」）。
3. **开始阅读**：点击文档进入章节，未解析页先显示原页图，随当前视口自动在后台解锁为流式网页。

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
- 失败页可加 `--retry-failed` 重试；自定义端点支持环境变量 `READWEB_OXR_BASE_URL` 与 `READWEB_OXR_API_KEY`。
- 本地 Docling 候选适配器位于可选依赖组 `local`（暂缓选型）。

</details>

## 开发验证

```sh
uv run pytest
uv run ruff check src tests
uv run pyright
```

## 项目文档

- [顶层设计纲领](docs/design.md) — 项目愿景、Progressive Unlock 与浏览器生态设计原则
- [技术栈与设计规范](docs/tech-spec.md) — 渲染规范、排版系统与架构约定
- [v2 实施计划](docs/v2-plan.md) · [v2 阶段验收](docs/spikes/v2-acceptance.md) · [v1 验收记录](docs/spikes/v1-acceptance.md)

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
