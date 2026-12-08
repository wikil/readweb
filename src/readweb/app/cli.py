import argparse
import os
import re
import sys
from pathlib import Path

from readweb.adapters.pdf.adapter import probe
from readweb.adapters.pdf.plugins.docling import DoclingParser
from readweb.adapters.pdf.plugins.oxr import ENDPOINT, OxrParser
from readweb.core.store import Store
from readweb.pipeline.normalize import flagged
from readweb.pipeline.parse import activate_engine, parse


def page_range(value, count):
    if not re.fullmatch(r"[1-9]\d*(?:-[1-9]\d*)?", value):
        raise ValueError("页码格式应为 3 或 3-5")
    parts = value.split("-")
    start, end = int(parts[0]), int(parts[-1])
    if not 1 <= start <= end <= count:
        raise ValueError(f"页码范围应在 1–{count} 内")
    return range(start, end + 1)


def main():
    ap = argparse.ArgumentParser(prog="readweb")
    sub = ap.add_subparsers(dest="command", required=True)
    parser = sub.add_parser("parse", help="导入 PDF 并按页或章节解析")
    parser.add_argument("pdf", type=Path)
    parser.add_argument(
        "--engine",
        choices=["docling-std", "docling-vlm", "oxr-api"],
        required=True,
        help="显式选择 oxr-api 会将所选页图发往第三方；本地候选需安装 local 依赖组",
    )
    sel = parser.add_mutually_exclusive_group()
    sel.add_argument("--pages")
    sel.add_argument("--chapter", help="章节序号（从 1 起）或 slug")
    parser.add_argument("--retry-failed", action="store_true")
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8000)
    for cmd in [parser, serve]:
        cmd.add_argument(
            "--store",
            type=Path,
            default=Path(os.environ.get("READWEB_STORE", "local/store")),
        )
    args = ap.parse_args()
    if args.command == "serve":
        import uvicorn

        from .web import create_app

        uvicorn.run(create_app(args.store), host="127.0.0.1", port=args.port)
        return
    try:
        plugin = (
            OxrParser(
                os.environ.get("READWEB_OXR_BASE_URL", ENDPOINT),
                os.environ.get("READWEB_OXR_API_KEY"),
            )
            if args.engine == "oxr-api"
            else DoclingParser(args.engine)
        )
        if plugin.info.remote:
            print(plugin.info.privacy_notice, file=sys.stderr, flush=True)
        directory, meta = Store(args.store).import_pdf(args.pdf, probe)
        if args.pages:
            pages = page_range(args.pages, meta.page_count)
        else:
            chapter = meta.chapters[0]
            if args.chapter:
                chapter = next(
                    (
                        c
                        for i, c in enumerate(meta.chapters, 1)
                        if args.chapter in {str(i), c.slug}
                    ),
                    None,
                )
                if chapter is None:
                    raise ValueError("章节不存在")
            pages = range(chapter.start_page, chapter.end_page + 1)
        engine = activate_engine(directory, plugin.info)
        print(f"/read/{meta.doc_id} · {meta.page_count} 页", flush=True)
        failed, unchecked, warnings = [], [], []
        for n, sl, state in parse(
            directory, meta, engine, plugin, pages, args.retry_failed
        ):
            if state != "ok":
                unchecked.append(n)
            if sl and sl.status == "failed":
                failed.append(n)
            if sl and (
                flagged(sl.signals) or any(b.type == "fallback" for b in sl.blocks)
            ):
                warnings.append(n)
            sig = sl.signals if sl else None
            scores = (
                f"recall={sig.text_recall:.3f} precision={sig.text_precision:.3f}"
                if sig and sig.text_recall is not None
                else "未评分"
            )
            print(
                f"p{n:04} {sl.status if sl else '扫描页'} {scores}"
                + (" · 请查看原页" if n in warnings else ""),
                flush=True,
            )
        print(f"需核对 {warnings} · 无可信文本层 {unchecked} · 失败 {failed}")
        if failed:
            raise SystemExit(1)
    except (OSError, ValueError, ImportError) as exc:
        ap.exit(2, f"readweb: {exc}\n")
