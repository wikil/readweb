# 渐进插入与浏览器扩展实验

> **状态**：已完成（对应 v1 Task 0b，2026-12-04）——已拍板采用服务端原生 MathML、章节级 Dublin Core 身份标识与语种抽样策略，结论已落地至 v1/v2 渲染器。

阅读器采用服务端原生 MathML。Chrome 中对同一个行内公式 `x+y` 取整段 `textContent`，原生 MathML 出现一次。KaTeX 0.19.1 默认输出出现三次。在先插入源码再渲染的对照组，MutationObserver 依次观察到原始美元符和最终公式。服务端生成 MathML 后，首次响应直接包含定型公式。复制处理器只操作选区副本，真实论文上的 Cmd+C 已还原 LaTeX。

## 扩展实测（2026-12-04）

| 场景 | 观察 |
| --- | --- |
| 沉浸式翻译 1.36.1，隔离 Chromium 配置 | 合成段落与稍后插入的段落均产生中文译文，原文及译文均保留 MathML。Attention、Swin 的第 3–4 页已观察到中文正文，页码锚点的文本均为空。扩展可克隆公式和锚点，因此活动 DOM 的节点数会增加。 |
| Chrome 内置英译中 | 使用独立、有界面的 Chrome 配置，开启英文自动译为中文。两篇真实样本均出现中文正文，公式数分别保持 34 和 33，页码锚点保持空文本。Attention 翻译启动后追加的测试句也得到中文。 |
| 页面语种 | 首轮真实页面未声明源语言时，两种环境均出现未触发翻译的情况。阅读页现从已解析正文抽样推断语言，给这两篇论文输出 `lang="en"`。目录等控件单独声明中文。按已知源语言与扩展就绪时序复测后，两组都触发了翻译。 |
| Hypothesis 1.1772.0.0 | 在两个本机端口上打开同一合成章节，扩展的检索请求使用相同的 `urn:x-dc:…`，另一章使用不同标识。对检索请求回放本地合成批注，两个端口都在相同单词上恢复高亮，另一章没有高亮。此实验覆盖真实客户端的查询与定位，服务端保存账户批注的步骤未执行。保留章节级 Dublin Core 标识，省略 canonical。 |
| 原页核对与移动视口 | 在 Attention 阅读页点击公式核对，原生 dialog 显示已解码页图与非零 bbox 高亮，Esc 关闭。手机视口 390px 时页面宽度为 390px。 |

插件实验采用临时个人资料。双栏抽查、四篇全文指标与数学排版耗时见 [v1 API 验收](v1-acceptance.md)。Hypothesis 关于章节身份的解释见[官方元数据说明](https://web.hypothes.is/help/how-hypothesis-interacts-with-document-metadata/)。

## 复验静态对照

将 [progressive.html](progressive.html) 复制到临时目录，同目录放入 KaTeX 0.19.1 的 `dist/katex.min.js` 并命名为 `katex.js`。通过本机 HTTP 分别打开默认模式、`?mode=katex` 和 `?mode=late`，观察控制台的 `observations`。阅读器运行时全部数学资源均在本机。
