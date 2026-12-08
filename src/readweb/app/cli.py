import argparse
import os
import re
import socket
import sys
import webbrowser
from pathlib import Path

from platformdirs import user_data_dir

from readweb.adapters.pdf.plugin_base import EngineUnavailable
from readweb.adapters.pdf.plugins.docling import DoclingParser
from readweb.adapters.pdf.plugins.oxr import ENDPOINT, OxrParser
from readweb.core.store import Store
from readweb.pipeline.normalize import flagged
from readweb.pipeline.parse import activate_engine, import_pdf, parse


def resolve_store_root(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit.expanduser()
    if value := os.environ.get("READWEB_STORE"):
        return Path(value).expanduser()
    return Path(user_data_dir("readweb"))


def serve_app(args):
    import uvicorn

    from .auth import is_loopback
    from .web import create_app

    local = is_loopback(args.host)
    port = [args.port]

    def open_workbench():
        host = f"[{args.host}]" if ":" in args.host else args.host
        webbrowser.open(f"http://{host}:{port[0]}/")

    app = create_app(
        resolve_store_root(args.store),
        host=args.host,
        upload_limit=args.max_upload_mb * 1024 * 1024,
        page_limit=args.max_pages,
        on_startup=(
            open_workbench
            if local
            and not args.no_open
            and not os.environ.get("READWEB_PUBLIC_ORIGIN")
            else None
        ),
    )

    class Server(uvicorn.Server):
        async def shutdown(self, sockets=None):
            app.state.scheduler.request_shutdown()
            await super().shutdown(sockets=sockets)

    config = uvicorn.Config(
        app,
        host=args.host,
        port=args.port,
        timeout_graceful_shutdown=3,
        proxy_headers=False,
    )
    if not local:
        Server(config).run()
        return
    address = args.host if args.host != "localhost" else "127.0.0.1"
    with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((address, args.port))
        except OSError:
            sock.bind((address, 0))
        port[0] = sock.getsockname()[1]
        config.port = port[0]
        Server(config).run(sockets=[sock])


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
    serve = sub.add_parser("serve", help="启动 Web 阅读工作台")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--no-open", action="store_true")
    serve.add_argument("--max-upload-mb", type=int, default=500)
    serve.add_argument("--max-pages", type=int, default=5000)
    for cmd in [parser, serve]:
        cmd.add_argument(
            "--store",
            type=Path,
        )
    argv = sys.argv[1:]
    if not argv or argv[0] not in {"serve", "parse", "--help", "-h"}:
        argv = ["serve", *argv]
    args = ap.parse_args(argv)
    if args.command == "serve":
        if not (args.max_upload_mb > 0 and args.max_pages > 0):
            ap.error("Upload and page limits must be positive")
        try:
            serve_app(args)
        except (OSError, ValueError) as exc:
            ap.exit(2, f"readweb: {exc}\n")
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
        directory, meta = import_pdf(Store(resolve_store_root(args.store)), args.pdf)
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
        engine = activate_engine(directory, plugin.info, invalidate=True)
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
    except (OSError, ValueError, ImportError, EngineUnavailable) as exc:
        ap.exit(2, f"readweb: {exc}\n")
