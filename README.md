<h1 align="center">ReadWeb</h1>

<p align="center">
  Turn PDFs — research papers, textbooks, and ebooks — into <strong>clean, semantic, progressively unlocked web pages</strong> built for your browser ecosystem.
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <img src="docs/assets/demo.gif" alt="ReadWeb demo: redesigned bookshelf, instant original page preview, progressive SSE unlock into flowing HTML with native MathML, and side-by-side original PDF comparison with formula bounding-box sync" width="900">
</p>

<p align="center">
  <sub>Redesigned bookshelf → <strong>instant page preview</strong> with zero wait → <strong>progressive SSE unlock</strong> into flowing HTML &amp; native MathML → <strong>side-by-side HD PDF comparison</strong> with exact formula sync</sub>
</p>

---

## Why ReadWeb

- **Instant Open, Progressive Unlock**: Drag and drop PDFs anywhere onto the bookshelf for instant table of contents and page previews. Single-chapter papers jump straight into the reader; multi-chapter books open an overview contents page. Pages around your reading viewport parse first and replace placeholders in-place over SSE — no waiting for a 1,000-page textbook to finish.
- **Native MathML & Clean Reflow**: Inline and display equations render as standard native MathML, cross-page paragraphs stitch seamlessly, figures and tables stay crisp, and text-layer completeness checks automatically flag suspected omissions.
- **Side-by-Side Original PDF Comparison**: Toggle the sticky, resizable right-hand HD PDF pane (`原页`, `P`) for continuous original-page verification with zoom and automatic Dark Mode night invert. It follows your reading scroll automatically; jump **Web → PDF** via `Alt+Click`, formula `看原页`, `Shift+P`, or text selection `原页` (works on translated selections too), and click anywhere on the original PDF (**PDF → Web**) to jump back to flowing prose or prioritize unparsed pages.
- **Floating TOC & Zero-Mutation Highlights / Open Notes**: A unified side rail (`☰`, `T`) — docked on wide screens, drawer on narrow screens — houses both Chapter Outline / Full-Book TOC and Highlights / Notes. Highlights use the CSS Custom Highlight API with **zero runtime DOM mutation**, preserve LaTeX formulas in quotes, and export/import freely in open **JSON** and **Markdown** formats.
- **Built for the Browser Ecosystem**: Instead of building closed translation or dictionary silos, ReadWeb outputs clean semantic DOM with chapter language tags, `translate="no"` protection on formulas and code, zero-text page markers, and chapter-level `dc.identifier` — working out of the box with Immersive Translate, pop-up dictionaries, Hypothesis, and AI sidebars.
- **Multi-Engine Recognition & Privacy Control**: Configure and switch recognition services in-place from either the bookshelf or reader — including free, key-less **`免费云端识别 (OXR)`** (with explicit model-improvement disclosure on the card), fast pay-per-page **DeepSeek OCR**, and optional local Docling adapters. Explicit privacy confirmation is required before any page image leaves your machine, with per-engine cache isolation and per-book service switching.

## Browser Extensions & Dark Mode

<p align="center">
  <img src="docs/assets/demo-bilingual-dark.gif" alt="ReadWeb with live Immersive Translate bilingual reading, intact inline and display native MathML, Soft Ink Dark Mode, and side-by-side inverted original PDF comparison" width="900">
</p>

<p align="center">
  <sub>Live bilingual reading with <strong>Immersive Translate</strong> (inline &amp; display MathML stay intact) → <strong>Soft Ink Dark Mode</strong> via <code>Aa</code> → synced <strong>inverted original PDF</strong> side-by-side</sub>
</p>

## Deep Reading Workbench

### Floating TOC, Zero-Mutation Highlights & Open Notes

<p align="center">
  <img src="docs/assets/demo-workbench.gif" alt="ReadWeb deep reading workflow: floating TOC side rail, zero-mutation highlight and LaTeX note creation, Aa appearance switching to Dark Mode, and automatic side-by-side PDF night invert" width="900">
</p>

<p align="center">
  <sub>Select text (including inline MathML) to highlight &amp; annotate with <strong>zero DOM mutation</strong> → manage &amp; export LaTeX notes in the <strong>floating side rail</strong> → adjust theme, font size &amp; line measure in <strong><code>Aa</code></strong></sub>
</p>

### Ultra-Wide 3-Pane Reading & Card-Based Service Setup

<table>
  <tr>
    <td width="54%" align="center">
      <img src="docs/assets/triple-pane.png" alt="Ultra-wide 3-pane workbench with docked Notes rail, flowing native MathML and highlights, and synced HD original PDF comparison" width="100%">
      <br>
      <sub><strong>3-Pane Workbench</strong>: Docked TOC / Notes rail + flowing native MathML &amp; zero-mutation highlights + synced HD original PDF pane</sub>
    </td>
    <td width="46%" align="center">
      <img src="docs/assets/shelf-services.png" alt="Redesigned bookshelf with card-based recognition service dialog showing OXR free cloud recognition and DeepSeek OCR" width="100%">
      <br>
      <sub><strong>Recognition Services</strong>: Card-based setup with transparent privacy &amp; pricing, plus a top-bar quick switcher on the bookshelf</sub>
    </td>
  </tr>
</table>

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
2. **Enable a Recognition Service**: Click the **service status capsule** in the top bar (on the bookshelf it opens a **quick-switcher dropdown** with one-click switching for ready services and a **Configure & Manage** entry; inside the reader it opens the card-based dialog in-place) — choose **`免费云端识别 (OXR)`** (free, no key; card explicitly notes that the provider may use sent pages to improve its models) or **DeepSeek OCR** (pay-per-page API key) and confirm in one step.
3. **Start Reading**: Unparsed pages display their original scan immediately and unlock into flowing web prose as you read. From the single-tier sticky reader bar you can:
   - Toggle the **TOC & Notes rail** (`☰`, `T`) and create zero-mutation highlights or notes by selecting text.
   - Click the **page indicator** (`G`) to jump by printed or PDF physical page automatically.
   - Toggle **side-by-side original PDF comparison** (`原页`, `P`), pin a paragraph (`Shift+P` / `Alt+Click`), or inspect any equation (`看原页`).
   - Adjust **theme** (System / Warm Paper `暖纸` / Soft Ink `柔墨`), **font size**, and **line measure** (`Aa`).
   - Open the **`⋯` task menu** to re-recognize a page/chapter or switch a book's future service (with page count & cost estimates), view **keyboard shortcuts** (`?`), and move seamlessly across chapters with the bottom prev/next pager.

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
- Add `--retry-failed` to retry failed pages; customize the remote endpoint with `READWEB_OXR_BASE_URL` / `READWEB_OXR_API_KEY` or pass `--engine deepseek-ocr`.
- Local Docling adapters live in the optional `local` dependency group (local model selection currently paused).

</details>

## Development

```sh
uv run pytest
uv run ruff check src tests
uv run pyright
```

Architecture and engineering notes live in [`docs/`](docs/) (in Chinese).

## License

Released under the [MIT License](LICENSE).
