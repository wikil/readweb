# ReadWeb

将任意读物（PDF 论文、千页教材、电子书、文章等）按需转化为**纯净、语义化、对浏览器扩展生态友好的流式网页**，为所有读者提供零门槛的浏览器阅读体验。

当前可用版本通过 OXR API 按页解析 PDF，在本机浏览器中连续阅读章节。四篇论文的实测质量见 [v1 验收记录](docs/spikes/v1-acceptance.md)。

## 本机使用

在仓库根目录运行：

```sh
uv run --extra remote readweb parse local/14-attention-is-all-you-need.pdf --engine oxr-api --pages 3-4
uv run readweb serve
```

打开 [本机阅读页](http://127.0.0.1:8000/)，选择文档和章节。未解析页显示原图，再次运行解析命令并刷新页面即可继续阅读。点击页码或“核对原式”可对照原页。示例中的 PDF 为本地实验资产，也可以传入自己的文件路径。

- `--pages 3-4` 选择物理页码，`--chapter 3` 或 `--chapter <slug>` 选择章节。省略两者时解析第一章。失败页可用相同参数加 `--retry-failed` 重试。
- `--engine oxr-api` 将选中的页面图像发送到第三方免费服务，该服务可能用数据改进模型。实测端点为 OXR 中国镜像。可通过本机环境变量 `READWEB_OXR_BASE_URL`、`READWEB_OXR_API_KEY` 配置其他服务，兼容性需另行验证。
- 导入的 PDF、原页、raw、Slice 和裁图默认在 `local/store/`。`READWEB_STORE` 或两个子命令各自的 `--store` 可指定其他目录。`serve --port 8765` 可改端口。
- Docling 标准与 VLM 适配器在可选依赖组 `local` 中。本地模型部署与实测选型已暂缓。

## 开发验证

```sh
uv run pytest
uv run ruff check
uv run pyright
```

## 核心理念

- **Web 体验优先**：开箱即用的 Web 阅读工作台，导入即读；支持本地运行与私有部署。
- **渐进式即开即读（Progressive Unlock）**：面向长文档与大部头书籍，按阅读视口按需解析、随读随解锁，无需等待整本书解析完成。
- **借力浏览器生态，不造封闭轮子**：不自建翻译、词典、TTS 或封闭笔记系统；专注输出对沉浸式翻译、划词词典、批注高亮、侧边栏 AI 伴读高度友好的标准语义 DOM，确保数学公式、代码块和正文在扩展介入及复制粘贴时完好无损。
- **可核对原文**：保留出处页码与坐标映射，随时对照原始页面，支持公式与图表核对。
- **可插拔解析引擎**：统一 Block 流 IR，底层解析引擎支持本地模型（如 Docling / Granite-Docling-MLX）与远程解析 API 灵活切换。

## 项目文档

- [顶层设计纲领（Architecture & North Star）](docs/design.md)
- [技术栈与设计规范（Tech Stack & Design Spec）](docs/tech-spec.md)
- [v1 实施计划](docs/v1-plan.md)

## 许可证

本项目基于 [MIT License](LICENSE) 开源。
