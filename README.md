<h1 align="center">ReadWeb</h1>

<p align="center">
  Turn PDFs — research papers, textbooks, and ebooks — into <strong>clean, semantic, progressively unlocked web pages</strong> built for your browser ecosystem.
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <img src="docs/assets/demo.gif" alt="ReadWeb demo: bookshelf import, instant original page preview, progressive SSE unlock into flowing HTML with native MathML, and one-click original formula verification" width="880">
</p>

<p align="center">
  <sub>Open a PDF from the bookshelf → <strong>instant page preview</strong> with zero wait → <strong>progressive unlock</strong> into flowing HTML &amp; native MathML → <strong>one-click original page verification</strong></sub>
</p>

---

## Why ReadWeb

- **Instant Open, Progressive Unlock**: Drop a PDF into the bookshelf and get its table of contents and page images immediately. Pages around your current viewport parse first and replace placeholders in-place over SSE — no waiting for an entire 1,000-page textbook to finish.
- **Native MathML & Clean Reflow**: Inline and display equations render as standard native MathML, cross-page paragraphs stitch seamlessly, figures and tables stay crisp, and both printed/physical page jump and automatic Light/Dark mode are built in.
- **Built for the Browser Ecosystem**: Instead of rebuilding closed translation, dictionary, or note silos, ReadWeb outputs clean semantic DOM with chapter language tags and `translate="no"` protection on formulas and code — working out of the box with Immersive Translate, pop-up dictionaries, Hypothesis annotations, and AI sidebars.
- **Verify Against the Original Anytime**: Click any page marker or the equation check button (`核对原式`) to open the original PDF page with the exact source bounding box highlighted. Text-layer completeness checks flag suspected omissions automatically.
- **Pluggable Engines & Privacy Control**: Configure remote parsing endpoints in the workbench (OXR API supported with explicit privacy opt-in before any page image leaves your machine). The parser layer is decoupled for plugging in local models or self-hosted backends.

## Browser Extensions & Dark Mode

<p align="center">
  <img src="docs/assets/demo-bilingual-dark.gif" alt="ReadWeb with live Immersive Translate bilingual reading, intact native MathML formulas, and adaptive dark mode" width="880">
</p>

<p align="center">
  <sub>Live bilingual reading with <strong>Immersive Translate</strong> (inline &amp; display MathML stays intact) + automatic <strong>Dark Mode</strong> (<code>prefers-color-scheme: dark</code>)</sub>
</p>

## Quick Start

### Run Locally (Recommended)

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/):

```sh
git clone https://github.com/wikil/readweb.git
cd readweb
uv run readweb
```

This launches the local web workbench (default `http://127.0.0.1:8000`) and opens it in your browser:

1. **Import a PDF**: Drag and drop one or more PDFs anywhere onto the bookshelf window (or click **`+ 导入 PDF`**) for instant table of contents and page previews. Single-chapter papers jump straight into the reader; multi-chapter books open an overview contents page.
2. **Enable a Recognition Service**: Click the prominent **service status capsule** in the top bar (on the bookshelf it opens a **quick-switcher dropdown** with one-click switching for ready services and a **Configure & Manage** entry; inside the reader it opens the card-based dialog in-place) — choose **`免费云端识别 (OXR)`** (free, no key; card explicitly notes that the provider may use sent pages to improve its models) or **DeepSeek OCR** (pay-per-page API key) and confirm in one step.
3. **Start Reading**: Unparsed pages show their original scan immediately and unlock into flowing web prose as you read. Use the single-tier reader bar to click the page number to jump (`G`), toggle the original PDF page pane (`原页`, `P`), adjust theme / font size / measure (`Aa`), run page/chapter commands or switch a book's future service (`⋯`), and continue seamlessly with the bottom prev/next chapter pager.

> Data is stored in your OS user data directory by default. Override it with `--store <dir>` or `READWEB_STORE`. Use `uv run readweb serve --port 8765 --no-open` to change the port or disable auto-opening the browser.

<details>
<summary>Docker Private Deployment</summary>

Binding to a non-loopback address or setting a public origin automatically enables private-deployment auth and requires `READWEB_AUTH_TOKEN` (or `READWEB_AUTH_TOKEN_FILE`):

```sh
docker build -t readweb .
docker run -d -p 8000:8000 -v readweb-data:/data \
  -e READWEB_AUTH_TOKEN="replace-with-strong-token" \
  readweb
```

When serving behind a reverse proxy, also set `READWEB_PUBLIC_ORIGIN=https://your-domain.example`.

</details>

<details>
<summary>CLI Batch Parsing (Optional)</summary>

Pre-parse specific pages or chapters from the terminal before opening the workbench:

```sh
uv run readweb parse path/to/paper.pdf --engine oxr-api --pages 1-5
uv run readweb serve
```

- Use `--pages 1-5` for physical page ranges or `--chapter 3` / `--chapter <slug>` for a chapter (defaults to the first chapter when both are omitted).
- Add `--retry-failed` to retry failed pages; customize the remote endpoint with `READWEB_OXR_BASE_URL` and `READWEB_OXR_API_KEY`.
- Local Docling adapters live in the optional `local` dependency group (local model selection currently paused).

</details>

## Development

```sh
uv run pytest
uv run ruff check src tests
uv run pyright
```

## Documentation

*(Project design and engineering docs are currently written in Chinese.)*

- [Architecture & North Star](docs/design.md) — Vision, Progressive Unlock, and browser-ecosystem principles
- [Tech Stack & Design Spec](docs/tech-spec.md) — Rendering contract, typography, and architecture conventions
- [UI/UX Redesign Plan](docs/ui-ux-redesign-plan.md) — Redesigned bookshelf, card-based service setup, and single-tier reader workbench
- [v2 Plan](docs/v2-plan.md) · [v2 Acceptance](docs/spikes/v2-acceptance.md) · [v1 Acceptance](docs/spikes/v1-acceptance.md)

## License

Released under the [MIT License](LICENSE).
