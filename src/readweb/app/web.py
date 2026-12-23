"""ReadWeb workbench, read-only reader snapshots and progressive reader API."""

import asyncio
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import time
from typing import Annotated, Literal
from urllib.parse import quote

import anyio
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi import Path as ApiPath
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from pypdfium2 import PdfiumError
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from readweb.adapters.pdf.adapter import (
    PageLimitExceeded,
    crop_page,
    detail_page_webp,
    page_image,
)
from readweb.adapters.pdf.links import load as load_links
from readweb.adapters.pdf.plugins.remote import ProbeEndpointError, RemoteParser
from readweb.adapters.pdf.textlayer import language_for_chapter, probe_with_languages
from readweb.adapters.pdf.textlayer import load as load_textlayer
from readweb.core import annotations as ann
from readweb.core.config import (
    SettingsUpdate,
    load_config,
    update_settings,
)
from readweb.core.language import detect
from readweb.core.models import DocumentMeta, ReadingProgress
from readweb.core.store import Store, load_ready_slice, write_model
from readweb.pipeline.scheduler import CursorScheduler, ResolveEngine
from readweb.renderer.flow import (
    SegmentSlot,
    assemble_slots,
    compute_slot_diff,
    resolve_page_chapter,
)
from readweb.renderer.render import (
    book_toc,
    chapter_html,
    chapter_inputs,
    env,
    item_renderer,
    slice_revision,
)

from .auth import Security
from .engines import (
    ENGINE_NAMES,
    PROVIDERS,
    EngineRegistry,
    engine_price,
)


class EngineTest(BaseModel):
    provider: str | None = None


class Cursor(BaseModel):
    client_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    chapter_slug: str
    page: int = Field(ge=1)
    hidden: bool = False


class Reparse(BaseModel):
    chapter_slug: str
    page: int | None = Field(default=None, ge=1)
    engine: str | None = None
    action: Literal["retry", "remaining", "switch"] = "retry"
    limit: int = Field(default=8, ge=1, le=5000)


class DocEngineUpdate(BaseModel):
    engine: str = Field(min_length=1, max_length=100)


class MigrateEngines(BaseModel):
    target_engine: str | None = None
    doc_ids: list[str] | None = None


def _event(kind, payload):
    return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _track_asset_disconnects(app: ASGIApp) -> ASGIApp:
    # is_disconnected() uses a cancelled scope. BaseHTTPMiddleware can consume
    # http.disconnect and then get cancelled before it reaches the endpoint.
    async def track(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/assets/"):
            await app(scope, receive, send)
            return

        async def receive_asset() -> Message:
            message = await receive()
            if message["type"] == "http.disconnect":
                scope["readweb.asset_disconnected"] = True
            return message

        await app(scope, receive_asset, send)

    return track


def sweep_abandoned_uploads(root: Path) -> None:
    for directory in root.glob(".trash-*"):
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory, ignore_errors=True)
    cutoff = time() - 24 * 60 * 60
    for path in (root / ".uploads").glob("*.pdf"):
        try:
            if (
                not path.is_symlink()
                and path.is_file()
                and path.stat().st_mtime < cutoff
            ):
                path.unlink(missing_ok=True)
        except FileNotFoundError:
            continue


def create_app(
    root: Path,
    *,
    host: str = "127.0.0.1",
    public_origin: str | None = None,
    upload_limit: int = 500 * 1024 * 1024,
    page_limit: int = 5000,
    resolve_engine: ResolveEngine | None = None,
    retry_delay: float = 0.5,
    on_startup: Callable[[], None] | None = None,
) -> FastAPI:
    security = Security(root, host, public_origin)
    registry = EngineRegistry(root, private=security.private)
    engine_for = resolve_engine or registry.resolve
    scheduler = CursorScheduler(root, engine_for, retry_delay=retry_delay)
    render_limiter = anyio.CapacityLimiter(4)
    hq_render_limiter = anyio.CapacityLimiter(2)
    mutations = asyncio.Lock()

    async def serialize_mutation():
        # While the cursor inspects disk, prevent API writes from changing the
        # selected engine, page overrides or document beneath its queue plan.
        async with mutations:
            yield

    @asynccontextmanager
    async def lifespan(_app):
        await anyio.to_thread.run_sync(sweep_abandoned_uploads, root)
        await anyio.to_thread.run_sync(
            detect,
            "This example sentence prepares the language detector before the first document is opened.",
        )
        if on_startup:
            asyncio.get_running_loop().call_later(0.2, on_startup)
        try:
            yield
        finally:
            await scheduler.shutdown()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.scheduler = scheduler

    def wake_readers():
        for doc_id in list(scheduler.watchers):
            scheduler.notify(doc_id)

    security.install(app, wake_readers)
    app.add_middleware(_track_asset_disconnects)
    app.mount(
        "/static",
        StaticFiles(directory=Path(__file__).resolve().parents[1] / "renderer/static"),
        name="static",
    )

    def doc(doc_id):
        if not re.fullmatch("[a-f0-9]{12}", doc_id) or doc_id in scheduler.tombstones:
            raise HTTPException(404)
        directory = root / doc_id
        try:
            return directory, DocumentMeta.model_validate_json(
                (directory / "meta.json").read_bytes()
            )
        except FileNotFoundError:
            raise HTTPException(404) from None

    def chapter_for(meta, slug):
        chapter = next((c for c in meta.chapters if c.slug == slug), None)
        if chapter is None:
            raise HTTPException(404)
        return chapter

    def checked_page(meta, page):
        if not 1 <= page <= meta.page_count:
            raise HTTPException(404)

    def page_context(directory, pages, state, default):
        fallback = default.info.namespace if default else ""
        ns = {n: state.namespace_for(n, fallback) for n in pages}
        infos = {
            namespace: Store.read_engine_info(directory, namespace)
            for namespace in set(ns.values())
        }
        if default and infos.get(fallback) is None:
            infos[fallback] = default.info
        # An explicitly switched page may still be awaiting its first atomic
        # commit. Its OCR capability must not depend on the current default.
        for namespace, info in infos.items():
            if namespace and info is None:
                spec = engine_for(directory, namespace)
                if spec and spec.info.namespace == namespace:
                    infos[namespace] = spec.info
        ocr = {
            n: bool(infos[namespace] and infos[namespace].supports_ocr)
            for n, namespace in ns.items()
        }
        return ns, ocr

    def snapshot(directory, meta, chapter):
        while True:
            with scheduler.document_lock(meta.doc_id):
                state = Store.read_state(directory)
                with scheduler.guard:
                    blocked = {
                        (namespace, n)
                        for did, namespace, n in scheduler.blocked
                        if did == meta.doc_id
                    }
            ns, ocr = page_context(
                directory,
                range(chapter.start_page, chapter.end_page + 1),
                state,
                engine_for(directory, ""),
            )
            inputs = chapter_inputs(
                directory, chapter, ns, ocr, blocked=blocked, fresh=True
            )
            with scheduler.document_lock(meta.doc_id):
                # A forced replacement can stage an old slice while this
                # snapshot is being read. Re-read under the new render generation.
                if Store.read_state(directory).render_gen == state.render_gen:
                    return state, inputs

    def ready_pages(directory, meta, state):
        default = engine_for(directory, "")
        fallback = default.info.namespace if default else ""
        pages = set()
        for n in range(1, meta.page_count + 1):
            ns = state.namespace_for(n, fallback)
            if (
                ns
                and (directory / "engines" / ns / "slices" / f"p{n:04}.json").is_file()
            ):
                pages.add(n)
        return pages

    def resolve_page(directory, meta, page, y=None):
        checked_page(meta, page)
        state = Store.read_state(directory)
        namespace = state.namespace_for(page)
        if not namespace:
            spec = engine_for(directory, "")
            namespace = spec.info.namespace if spec else ""
        sl = (
            load_ready_slice(directory / "engines" / namespace, page)
            if Store.read_engine_info(directory, namespace)
            else None
        )
        links = load_links(directory)
        chapter = resolve_page_chapter(
            meta, page, y, sl, links.bookmark_y if links else None
        )
        if chapter is None:
            raise HTTPException(404)
        return chapter

    def describe_settings(config=None):
        cfg = config if config is not None else load_config(root)
        return registry.describe(
            cfg, error_namespaces=scheduler.engine_config_errors.keys()
        )

    def doc_note_count(directory: Path) -> int:
        try:
            return len(ann.AnnotationStore.read(directory).annotations)
        except ValueError:
            return 0

    def effective_doc_engine(directory: Path, state) -> str:
        ns = state.active_engine
        if ns:
            return ns.split("@", 1)[0]
        default = engine_for(directory, "")
        return default.info.name if default else ""

    def doc_engine_summary(default_engine_id: str) -> dict:
        mismatched_ids: list[str] = []
        mismatched_labels: set[str] = set()
        for path in sorted(root.glob("*/meta.json")):
            doc_id = path.parent.name
            if doc_id in scheduler.tombstones or not re.fullmatch(
                "[a-f0-9]{12}", doc_id
            ):
                continue
            state = Store.read_state(path.parent)
            if not state.active_engine:
                continue
            current_id = state.active_engine.split("@", 1)[0]
            if current_id != default_engine_id:
                mismatched_ids.append(doc_id)
                mismatched_labels.add(ENGINE_NAMES.get(current_id, current_id))
        return {
            "mismatched": len(mismatched_ids),
            "mismatched_labels": sorted(mismatched_labels),
            "doc_ids": mismatched_ids,
        }

    def switch_document_engine(directory: Path, meta: DocumentMeta, target_spec):
        target_ns = target_spec.info.namespace
        target_id = target_spec.info.name
        with scheduler.document_lock(meta.doc_id):
            if meta.doc_id in scheduler.tombstones or not (
                directory / "meta.json"
            ).is_file():
                raise HTTPException(404)
            state = Store.read_state(directory)
            old_ns = state.active_engine
            if old_ns == target_ns:
                return {
                    "doc_id": meta.doc_id,
                    "active_engine": target_ns,
                    "engine": target_id,
                    "label": ENGINE_NAMES.get(target_id, target_id),
                    "preserved_pages": 0,
                    "changed": False,
                }
            preserved: dict[int, str] = {}
            if old_ns:
                old_dir = directory / "engines" / old_ns
                for n in range(1, meta.page_count + 1):
                    if n in state.page_overrides:
                        continue
                    sl = load_ready_slice(old_dir, n)
                    if sl is not None and sl.status == "ok":
                        preserved[n] = old_ns

            def apply_switch(latest):
                latest.page_overrides.update(preserved)
                latest.active_engine = target_ns

            Store.update_state(directory, apply_switch)
        return {
            "doc_id": meta.doc_id,
            "active_engine": target_ns,
            "engine": target_id,
            "label": ENGINE_NAMES.get(target_id, target_id),
            "preserved_pages": len(preserved),
            "changed": True,
        }

    def last_activity_ts(meta_path: Path, state) -> float:
        candidates = []
        if state.last_opened_at is not None:
            candidates.append(state.last_opened_at.timestamp())
        if state.progress is not None and state.progress.updated_at is not None:
            candidates.append(state.progress.updated_at.timestamp())
        try:
            candidates.append(meta_path.stat().st_mtime)
        except OSError:
            pass
        return max(candidates, default=0.0)

    def resume_url(directory, meta, state):
        if p := state.progress:
            if 1 <= p.page <= meta.page_count:
                if any(
                    c.slug == p.chapter_slug and c.start_page <= p.page <= c.end_page
                    for c in meta.chapters
                ):
                    return f"/read/{meta.doc_id}/{p.chapter_slug}#page-{p.page}"
                return f"/read/{meta.doc_id}/@p{p.page}"
        return f"/read/{meta.doc_id}/{meta.chapters[0].slug}"

    @app.get("/", response_class=HTMLResponse)
    def library():
        cards = []
        unparsed_total = 0
        for path in sorted(root.glob("*/meta.json")):
            if path.parent.name in scheduler.tombstones or not re.fullmatch(
                "[a-f0-9]{12}", path.parent.name
            ):
                continue
            try:
                meta = DocumentMeta.model_validate_json(path.read_bytes())
            except FileNotFoundError:
                continue
            state = Store.read_state(path.parent)
            ready_count = len(ready_pages(path.parent, meta, state))
            unparsed_total += max(0, meta.page_count - ready_count)
            single = len(meta.chapters) == 1
            entry_url = (
                f"/read/{meta.doc_id}/{meta.chapters[0].slug}"
                if single
                else f"/read/{meta.doc_id}"
            )
            progress = state.progress
            has_progress = progress is not None and 1 <= progress.page <= meta.page_count
            read_page = progress.page if has_progress else 0
            read_label = (
                (meta.pages[read_page - 1].label or str(read_page))
                if has_progress
                else ""
            )
            read_chapter_title = ""
            if has_progress:
                matched_ch = next(
                    (c for c in meta.chapters if c.slug == progress.chapter_slug),
                    None,
                )
                read_chapter_title = matched_ch.title if matched_ch else ""
            doc_eng = effective_doc_engine(path.parent, state)
            cards.append(
                {
                    "meta": meta,
                    "state": state,
                    "ready": ready_count,
                    "resume": resume_url(path.parent, meta, state),
                    "entry_url": entry_url,
                    "is_single_chapter": single,
                    "chapter_count": len(meta.chapters),
                    "has_progress": has_progress,
                    "read_page": read_page,
                    "read_label": read_label,
                    "read_chapter_title": read_chapter_title,
                    "read_percent": (
                        min(100, round(read_page / meta.page_count * 100))
                        if has_progress and meta.page_count
                        else 0
                    ),
                    "parsed_percent": (
                        min(100, round(ready_count / meta.page_count * 100))
                        if meta.page_count
                        else 0
                    ),
                    "note_count": doc_note_count(path.parent),
                    "doc_engine": doc_eng,
                    "doc_engine_label": ENGINE_NAMES.get(doc_eng, doc_eng)
                    if doc_eng
                    else "",
                    "last_activity": last_activity_ts(path, state),
                }
            )
        cards.sort(key=lambda c: c["last_activity"], reverse=True)
        spotlight = (
            next((c for c in cards if c["has_progress"]), None)
            if len(cards) >= 2
            else None
        )
        engine_settings = describe_settings()
        return env.get_template("library.html").render(
            documents=cards,
            spotlight=spotlight,
            auth_enabled=security.private,
            engine_settings=engine_settings,
            engine_status=engine_settings["engine_status"],
            unparsed_total=unparsed_total,
        )

    @app.post("/api/docs", status_code=201)
    async def upload(request: Request):
        if (
            request.headers.get("content-type", "").partition(";")[0].strip().lower()
            != "application/pdf"
        ):
            raise HTTPException(415, "请选择 PDF 文件")
        filename = request.headers.get("x-filename", "document.pdf")
        from urllib.parse import unquote

        title = Path(unquote(filename).replace("\\", "/")).stem[:200] or "PDF"
        uploads = root / ".uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=uploads, suffix=".pdf")
        temp = Path(name)
        digest = sha256()
        total = 0
        try:
            with os.fdopen(fd, "wb") as stream:

                def append(chunk):
                    stream.write(chunk)
                    digest.update(chunk)

                async for chunk in request.stream():
                    total += len(chunk)
                    if total > upload_limit:
                        raise HTTPException(413, "PDF 超出文件大小限制")
                    await anyio.to_thread.run_sync(append, chunk)
            checksum = digest.hexdigest()
            doc_id = checksum[:12]
            directory = root / doc_id
            meta = await anyio.to_thread.run_sync(
                probe_with_languages, temp, checksum, title, page_limit
            )

            def publish():
                if doc_id in scheduler.tombstones and directory.exists():
                    raise HTTPException(409, "文档正在删除")
                if (directory / "meta.json").exists():
                    old = DocumentMeta.model_validate_json(
                        (directory / "meta.json").read_bytes()
                    )
                    if old.sha256 != checksum:
                        raise HTTPException(409, "文档标识冲突")
                    return old
                directory.mkdir(parents=True, exist_ok=True)
                os.replace(temp, directory / "source.pdf")
                write_model(directory / "meta.json", meta)
                return meta

            async with mutations:
                meta = await anyio.to_thread.run_sync(publish)
                scheduler.tombstones.discard(doc_id)
                scheduler.index_document(directory, meta)
            single = len(meta.chapters) == 1
            return {
                "doc_id": doc_id,
                "title": meta.title,
                "page_count": meta.page_count,
                "chapter_count": len(meta.chapters),
                "single_chapter": single,
                "url": (
                    f"/read/{doc_id}/{meta.chapters[0].slug}"
                    if single
                    else f"/read/{doc_id}"
                ),
            }
        except PageLimitExceeded:
            raise HTTPException(413, "PDF 超出页数限制") from None
        except (PdfiumError, ClientDisconnect):
            raise HTTPException(400, "无法读取 PDF") from None
        finally:
            temp.unlink(missing_ok=True)

    @app.delete("/api/docs/{doc_id}", dependencies=[Depends(serialize_mutation)])
    async def delete(doc_id: str):
        directory, _ = doc(doc_id)
        await scheduler.delete(directory, doc_id)
        return {"deleted": True}

    ann_base = "/api/docs/{doc_id}/annotations"

    async def limited_body(request: Request, limit: int) -> bytearray:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > limit:
                raise HTTPException(413, "批注请求过大")
            body.extend(chunk)
        return body

    async def single_body(request: Request):
        return await limited_body(request, ann.MAX_BODY)

    async def backup_body(request: Request):
        return await limited_body(request, ann.MAX_FILE)

    def read_annotations(doc_id, chapter=None):
        directory, meta = doc(doc_id)
        if chapter is not None:
            chapter_for(meta, chapter)
        try:
            return directory, meta, ann.AnnotationStore.read(directory)
        except ValueError:
            raise HTTPException(500, "批注文件损坏，请先备份原文件") from None

    @contextmanager
    def edit_annotations(doc_id):
        # Same lock as move_to_trash. The existence check in doc() must be inside.
        if not re.fullmatch("[a-f0-9]{12}", doc_id):
            raise HTTPException(404)
        with scheduler.document_lock(doc_id):
            directory, meta, store = read_annotations(doc_id)
            try:
                yield meta, store
                store.save(directory, meta)
            except ann.LimitExceeded as exc:
                raise HTTPException(413, str(exc)) from None
            except ValidationError:
                raise HTTPException(422, "批注格式或字段无效") from None
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

    def annotation_index(store, ann_id):
        for i, item in enumerate(store.annotations):
            if item.id == ann_id:
                return i
        raise HTTPException(404, "批注已不存在")

    @app.get(ann_base)
    def list_annotations(doc_id: str, request: Request, chapter: str | None = None):
        _, _, store = read_annotations(doc_id, chapter)
        data = json.dumps(
            {
                "annotations": [
                    a.model_dump(mode="json") for a in store.selected(chapter)
                ],
                "total": len(store.annotations),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        etag = '"' + sha256(data).hexdigest() + '"'
        headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
        if any(
            tag.strip().removeprefix("W/") in {"*", etag}
            for tag in request.headers.get("if-none-match", "").split(",")
        ):
            return Response(status_code=304, headers=headers)
        return Response(data, media_type="application/json", headers=headers)

    @app.post(ann_base, status_code=201)
    def add_annotation(doc_id: str, body: Annotated[bytearray, Depends(single_body)]):
        with edit_annotations(doc_id) as (_, store):
            item = ann.Annotation.create(ann.NewAnnotation.model_validate_json(body))
            store.annotations.append(item)
        return item

    @app.patch(ann_base + "/{ann_id}")
    def patch_annotation(
        doc_id: str,
        ann_id: Annotated[str, ApiPath(pattern=ann.ID_PATTERN)],
        body: Annotated[bytearray, Depends(single_body)],
    ):
        with edit_annotations(doc_id) as (_, store):
            change = ann.Patch.model_validate_json(body)
            idx = annotation_index(store, ann_id)
            old = store.annotations[idx]
            if change.expected_rev != old.rev:
                raise HTTPException(
                    409,
                    {
                        "message": "批注已在别处修改",
                        "current": old.model_dump(mode="json"),
                    },
                )
            item = change.apply(old)
            store.annotations[idx] = item
        return item

    @app.delete(ann_base + "/{ann_id}")
    def remove_annotation(
        doc_id: str, ann_id: Annotated[str, ApiPath(pattern=ann.ID_PATTERN)]
    ):
        with edit_annotations(doc_id) as (_, store):
            store.annotations.pop(annotation_index(store, ann_id))
        return {"deleted": True}

    def download(data, media_type, filename):
        return Response(
            data,
            media_type=media_type,
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(filename, safe=""),
                "Cache-Control": "private, no-store",
            },
        )

    @app.get(ann_base + "/export")
    def export_annotations(
        doc_id: str,
        request: Request,
        format: Literal["markdown", "json"] = "markdown",
        chapter: str | None = None,
        include_links: bool = True,
    ):
        _, meta, store = read_annotations(doc_id, chapter)
        backup = store.export(meta, chapter)
        name = backup.filename()
        if format == "json":
            return download(
                backup.model_dump_json(), "application/json", name + ".json"
            )
        origin = (security.public_origin or str(request.base_url)).rstrip("/")
        return download(
            backup.markdown(meta, origin if include_links else None),
            "text/markdown; charset=utf-8",
            name + ".md",
        )

    @app.post(ann_base + "/import")
    def import_annotations(
        doc_id: str,
        body: Annotated[bytearray, Depends(backup_body)],
        allow_hash_mismatch: bool = False,
        conflict: ann.Conflict = "skip",
    ):
        with edit_annotations(doc_id) as (meta, store):
            incoming = ann.Backup.model_validate_json(body)
            if incoming.doc_sha256 != meta.sha256 and not allow_hash_mismatch:
                raise HTTPException(
                    409,
                    {
                        "message": "导入文件与当前书籍的 SHA-256 不同",
                        "expected": meta.sha256,
                        "received": incoming.doc_sha256,
                    },
                )
            return store.merge(meta, incoming.annotations, conflict)

    @app.get("/api/annotations/export")
    def backup_library():
        def books():
            for path in sorted(root.glob("*/annotations.json")):
                doc_id = path.parent.name
                if not re.fullmatch("[a-f0-9]{12}", doc_id):
                    continue
                with scheduler.document_lock(doc_id):
                    if (
                        doc_id in scheduler.tombstones
                        or not (path.parent / "meta.json").is_file()
                    ):
                        continue
                    _, meta, store = read_annotations(doc_id)
                    if not store.annotations:
                        continue
                    backup = store.export(meta)
                yield meta, backup

        return download(
            ann.bookshelf_zip(books()), "application/zip", "ReadWeb-notes.zip"
        )

    @app.get("/read/{doc_id}", response_class=HTMLResponse)
    def contents(doc_id: str):
        directory, meta = doc(doc_id)
        if len(meta.chapters) == 1:
            return RedirectResponse(
                f"/read/{doc_id}/{meta.chapters[0].slug}", status_code=302
            )
        state = Store.read_state(directory)
        pages = ready_pages(directory, meta, state)
        counts = {
            c.slug: sum(n in pages for n in range(c.start_page, c.end_page + 1))
            for c in meta.chapters
        }
        ranges = {
            c.slug: (
                meta.pages[c.start_page - 1].label or c.start_page,
                meta.pages[c.end_page - 1].label or c.end_page,
            )
            for c in meta.chapters
        }
        progress = state.progress
        has_progress = progress is not None and 1 <= progress.page <= meta.page_count
        current_chapter_slug = progress.chapter_slug if has_progress else None
        current_chapter = (
            next((c for c in meta.chapters if c.slug == current_chapter_slug), None)
            if has_progress
            else None
        )
        current_page = progress.page if has_progress else None
        current_page_label = (
            (meta.pages[current_page - 1].label or str(current_page))
            if has_progress and current_page
            else ""
        )
        chapter_progress = {
            c.slug: {
                "ready": counts[c.slug],
                "total": max(1, c.end_page - c.start_page + 1),
                "percent": min(
                    100,
                    round(counts[c.slug] / max(1, c.end_page - c.start_page + 1) * 100),
                ),
                "is_current": c.slug == current_chapter_slug,
            }
            for c in meta.chapters
        }
        book = book_toc(meta)
        chapter_sections: dict[str, list[dict]] = {c.slug: [] for c in meta.chapters}
        chapter_titles = {c.slug: c.title for c in meta.chapters}
        for entry in book:
            if entry.slug not in chapter_sections:
                continue
            if entry.level <= 1 and entry.title == chapter_titles.get(entry.slug):
                continue
            lbl = meta.pages[entry.page - 1].label or str(entry.page)
            chapter_sections[entry.slug].append(
                {
                    "title": entry.title,
                    "page": entry.page,
                    "label": lbl,
                    "level": entry.level,
                    "url": f"/read/{doc_id}/{entry.slug}#page-{entry.page}",
                }
            )
        engine_settings = describe_settings()
        return env.get_template("contents.html").render(
            meta=meta,
            counts=counts,
            ranges=ranges,
            resume=resume_url(directory, meta, state),
            state=state,
            total_ready=len(pages),
            note_count=doc_note_count(directory),
            has_progress=has_progress,
            current_chapter_slug=current_chapter_slug,
            current_chapter_title=current_chapter.title if current_chapter else "",
            current_page=current_page,
            current_page_label=current_page_label,
            chapter_progress=chapter_progress,
            chapter_sections=chapter_sections,
            book=book,
            engine_settings=engine_settings,
            engine_status=engine_settings["engine_status"],
            auth_enabled=security.private,
        )

    @app.get("/read/{doc_id}/{slug}", response_class=HTMLResponse)
    def read(doc_id: str, slug: str, y: float | None = Query(None, ge=0, le=1)):
        directory, meta = doc(doc_id)
        if match := re.fullmatch(r"@p([1-9][0-9]{0,8})", slug):
            page = int(match[1])
            chapter = resolve_page(directory, meta, page, y)
            return RedirectResponse(
                f"/read/{doc_id}/{chapter.slug}#page-{page}", status_code=302
            )
        chapter = chapter_for(meta, slug)
        state, inputs = snapshot(directory, meta, chapter)
        slices, _index, ns_by_page, ocr_by_page = inputs
        idx = meta.chapters.index(chapter)

        def chapter_link(ch):
            start_lbl = meta.pages[ch.start_page - 1].label or str(ch.start_page)
            end_lbl = meta.pages[ch.end_page - 1].label or str(ch.end_page)
            return {
                "slug": ch.slug,
                "title": ch.title,
                "range_label": (
                    f"{start_lbl}"
                    if start_lbl == end_lbl
                    else f"{start_lbl}–{end_lbl}"
                ),
                "url": f"/read/{doc_id}/{ch.slug}",
            }

        prev_chapter = chapter_link(meta.chapters[idx - 1]) if idx > 0 else None
        next_chapter = (
            chapter_link(meta.chapters[idx + 1])
            if idx + 1 < len(meta.chapters)
            else None
        )
        config = load_config(root)
        engine_settings = describe_settings(config)
        doc_eng = effective_doc_engine(directory, state)
        price_lbl, price_val = engine_price(doc_eng)
        chapter_pages = range(chapter.start_page, chapter.end_page + 1)
        parsed_pages = sum(
            1 for n in chapter_pages if n in slices and slices[n].status == "ok"
        )
        failed_pages = sum(
            1
            for n in chapter_pages
            if (n in slices and slices[n].status == "failed")
            or scheduler.status.get((doc_id, ns_by_page.get(n, ""), n))
            in {"transient_failed", "fatal_failed", "engine_config_error"}
        )
        total_pages = chapter.end_page - chapter.start_page + 1
        chapter_stats = {
            "total_pages": total_pages,
            "parsed_pages": parsed_pages,
            "remaining_pages": max(0, total_pages - parsed_pages - failed_pages),
            "failed_pages": failed_pages,
        }
        return chapter_html(
            directory,
            meta,
            chapter,
            inputs=inputs,
            state=state,
            workbench=True,
            engines=registry.available(directory),
            prev_chapter=prev_chapter,
            next_chapter=next_chapter,
            engine_settings=engine_settings,
            engine_status=engine_settings["engine_status"],
            doc_engine=doc_eng,
            doc_engine_label=ENGINE_NAMES.get(doc_eng, doc_eng) if doc_eng else "",
            doc_engine_price_per_1k=price_val,
            doc_engine_price_label=price_lbl,
            engine_providers=registry.available_providers(
                directory, config, scheduler.engine_config_errors.keys()
            ),
            chapter_stats=chapter_stats,
            auth_enabled=security.private,
        )

    @app.get("/api/docs/{doc_id}/resolve-page")
    def jump(
        doc_id: str,
        q: str = Query(min_length=1, max_length=100),
        kind: Literal["printed", "physical", "auto"] = "auto",
        y: float | None = Query(None, ge=0, le=1),
    ):
        directory, meta = doc(doc_id)
        label = q.strip().casefold()
        numbers = {
            p.index
            for p in meta.pages
            if kind != "physical" and p.label and p.label.casefold() == label
        }
        if (
            kind != "printed"
            and label.isascii()
            and label.isdecimal()
            and 1 <= int(label) <= meta.page_count
        ):
            numbers.add(int(label))
        return [
            {
                "page": n,
                "label": meta.pages[n - 1].label or str(n),
                "chapter_title": (ch := resolve_page(directory, meta, n, y)).title,
                "url": f"/read/{doc_id}/{ch.slug}#page-{n}",
            }
            for n in sorted(numbers)
        ]

    @app.post("/api/docs/{doc_id}/cursor", dependencies=[Depends(serialize_mutation)])
    async def cursor(doc_id: str, body: Cursor):
        directory, meta = await anyio.to_thread.run_sync(doc, doc_id)
        chapter = chapter_for(meta, body.chapter_slug)
        if not chapter.start_page <= body.page <= chapter.end_page:
            raise HTTPException(422, "页码不在本章")
        if body.hidden:
            scheduler.expire_cursor(doc_id, body.client_id)
        else:
            scheduler.index_document(directory, meta)
            scheduler.begin_cursor(doc_id, body.client_id)
            pages = await anyio.to_thread.run_sync(
                scheduler.cursor,
                directory,
                meta,
                body.page,
                chapter.start_page,
                chapter.end_page,
            )
            scheduler.apply_cursor(directory, meta, body.client_id, pages)
        return {"queued": len(scheduler.pending)}

    @app.post("/api/docs/{doc_id}/progress")
    def progress(doc_id: str, body: ReadingProgress):
        directory, meta = doc(doc_id)
        chapter = chapter_for(meta, body.chapter_slug)
        if (
            not chapter.start_page <= body.page <= chapter.end_page
            or body.updated_at.tzinfo is None
        ):
            raise HTTPException(422, "无效的阅读进度")

        def update(state):
            if state.progress is None or body.updated_at >= state.progress.updated_at:
                state.progress = body
            state.last_opened_at = datetime.now(UTC)

        with scheduler.document_lock(doc_id):
            if doc_id in scheduler.tombstones:
                raise HTTPException(404)
            state = Store.update_state(directory, update)
        return state.progress

    @app.post("/api/docs/{doc_id}/engine", dependencies=[Depends(serialize_mutation)])
    async def set_doc_engine(doc_id: str, body: DocEngineUpdate):
        directory, meta = await anyio.to_thread.run_sync(doc, doc_id)
        target = engine_for(directory, body.engine)
        if target is None or target.factory is None:
            raise HTTPException(409, "识别服务不可用，请检查服务设置")
        res = await anyio.to_thread.run_sync(
            switch_document_engine, directory, meta, target
        )
        if res["changed"]:
            scheduler.notify(meta.doc_id)
            scheduler.wakeup.set()
        return res

    @app.post("/api/docs/engine/migrate", dependencies=[Depends(serialize_mutation)])
    async def migrate_doc_engines(body: MigrateEngines | None = None):
        req = body or MigrateEngines()
        config = load_config(root)
        target_name = req.target_engine or config.default_engine
        target = engine_for(root, target_name)
        if target is None or target.factory is None:
            raise HTTPException(409, "目标识别服务不可用，请检查服务设置")

        def run_migration():
            migrated = []
            allowed = set(req.doc_ids) if req.doc_ids is not None else None
            for path in sorted(root.glob("*/meta.json")):
                doc_id = path.parent.name
                if doc_id in scheduler.tombstones or not re.fullmatch(
                    "[a-f0-9]{12}", doc_id
                ):
                    continue
                if allowed is not None and doc_id not in allowed:
                    continue
                try:
                    meta = DocumentMeta.model_validate_json(path.read_bytes())
                except FileNotFoundError:
                    continue
                state = Store.read_state(path.parent)
                if not state.active_engine and allowed is None:
                    continue
                res = switch_document_engine(path.parent, meta, target)
                if res["changed"]:
                    migrated.append(res)
            return migrated

        migrated = await anyio.to_thread.run_sync(run_migration)
        for item in migrated:
            scheduler.notify(item["doc_id"])
        if migrated:
            scheduler.wakeup.set()
        return {
            "target_engine": target.info.namespace,
            "engine": target.info.name,
            "migrated": migrated,
            "count": len(migrated),
        }

    @app.post("/api/docs/{doc_id}/reparse", dependencies=[Depends(serialize_mutation)])
    async def reparse(doc_id: str, body: Reparse):
        directory, meta = doc(doc_id)
        chapter = chapter_for(meta, body.chapter_slug)
        if body.engine and (
            (requested := engine_for(directory, body.engine)) is None
            or requested.factory is None
        ):
            raise HTTPException(409, "解析引擎不可用，请安装对应依赖或检查引擎设置")
        if (
            body.page is not None
            and not chapter.start_page <= body.page <= chapter.end_page
        ):
            raise HTTPException(422, "页码不在本章")
        lo, hi = (
            (body.page, body.page)
            if body.page is not None
            else (chapter.start_page, chapter.end_page)
        )
        state = Store.read_state(directory)
        jobs = []
        overrides = {}
        invalidate = False
        skipped_same_engine = False
        for n in range(lo, hi + 1):
            current = state.namespace_for(n)
            if not current and (default := engine_for(directory, "")):
                current = default.info.namespace
            cached = (
                load_ready_slice(directory / "engines" / current, n)
                if current
                else None
            )
            if body.action == "remaining" and cached is not None:
                continue
            if (
                body.action == "retry"
                and body.page is None
                and cached
                and cached.status == "ok"
            ):
                continue
            spec = engine_for(directory, body.engine or current)
            if spec is None or spec.factory is None:
                continue
            target = spec.info.namespace
            explicitly_on_target = state.namespace_for(n) == target
            if (
                body.action == "switch"
                and target == current
                and (cached is not None or explicitly_on_target)
            ):
                skipped_same_engine = True
                continue
            switching = body.action == "switch" or target != current
            if switching or not state.namespace_for(n):
                overrides[n] = target
            key = doc_id, target, n
            working = key in scheduler.pending or any(
                k == key for k, _ in scheduler.active
            )
            force = (
                body.action == "retry"
                and not switching
                and (cached is not None or working)
            )
            jobs.append((n, spec, force))
            invalidate = invalidate or (cached is not None and (force or switching))
            if (
                body.action in {"remaining", "switch"}
                and body.page is None
                and len(jobs) >= body.limit
            ):
                break
        if not jobs and body.action == "switch" and skipped_same_engine:
            return {
                "queued": 0,
                "render_gen": state.render_gen,
                "reload": False,
            }
        if not jobs and (body.page is not None or body.action == "switch"):
            raise HTTPException(409, "解析引擎不可用，请启用引擎并确认隐私设置")
        updated = await anyio.to_thread.run_sync(
            scheduler.reparse, directory, meta, jobs, overrides, invalidate
        )
        return {
            "queued": len(jobs),
            "render_gen": updated.render_gen,
            "reload": updated.render_gen != state.render_gen,
        }

    @app.head("/api/docs/{doc_id}/chapters/{slug}/events")
    def event_status(doc_id: str, slug: str):
        _, meta = doc(doc_id)
        chapter_for(meta, slug)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.get("/api/docs/{doc_id}/chapters/{slug}/events")
    async def events(
        doc_id: str,
        slug: str,
        request: Request,
        gen: int,
        slots: str = Query("", max_length=160000),
        client_id: str | None = Query(None, pattern=r"^[a-zA-Z0-9_-]{1,80}$"),
    ):
        directory, meta = doc(doc_id)
        chapter = chapter_for(meta, slug)
        tracked = slots.split(",") if slots else []
        if len(set(tracked)) != len(tracked):
            raise HTTPException(422, "无效的占位列表")

        async def stream():
            nonlocal tracked
            dirty = scheduler.subscribe(doc_id)
            if client_id:
                scheduler.attached(doc_id, client_id)
            last_status = None
            try:
                while not await request.is_disconnected():
                    dirty.clear()
                    if not security.can_read(request):
                        yield _event("status", {"login_required": True})
                        return
                    if doc_id in scheduler.tombstones:
                        yield _event("gone", {})
                        return
                    if scheduler.closed:
                        return
                    state, (slices, index, ns, ocr) = await anyio.to_thread.run_sync(
                        snapshot, directory, meta, chapter
                    )
                    if doc_id in scheduler.tombstones:
                        yield _event("gone", {})
                        return
                    if state.render_gen != gen:
                        yield _event("invalidate", {"render_gen": state.render_gen})
                        return
                    language = language_for_chapter(meta, chapter.slug, index)
                    with scheduler.guard:
                        active_keys = {k for k, _ in scheduler.active}
                        pending_keys = set(scheduler.pending)
                        statuses = {}
                        for n in ns:
                            key = (doc_id, ns[n], n)
                            if key in scheduler.status:
                                statuses[n] = scheduler.status[key]
                            elif key in active_keys:
                                statuses[n] = "parsing"
                            elif key in pending_keys:
                                statuses[n] = "queued"
                    doc_eng = effective_doc_engine(directory, state)
                    status = {
                        "pages": statuses,
                        "language": language,
                        "engine_error": (
                            "识别服务鉴权失败或余额不足，请检查设置后重试"
                            if scheduler.engine_config_errors.keys() & ns.values()
                            else None
                        ),
                        "engine_enabled": any(
                            (spec := engine_for(directory, name)) is not None
                            and spec.factory
                            for name in set(ns.values())
                        ),
                        "doc_engine": doc_eng,
                        "engine_label": (
                            ENGINE_NAMES.get(doc_eng, doc_eng) if doc_eng else ""
                        ),
                    }
                    if status != last_status:
                        last_status = status
                        yield _event("status", status)
                    missing = {
                        int(match[1])
                        for slot in tracked
                        if (match := re.fullmatch(r"p(\d{4,}):full", slot))
                        and chapter.start_page <= int(match[1]) <= chapter.end_page
                    }
                    old_slices = {n: sl for n, sl in slices.items() if n not in missing}
                    old_index = index
                    if index and any(
                        index.states[n - 1] == "none" and not ocr[n] for n in missing
                    ):
                        states = index.states[:]
                        for n in missing:
                            if states[n - 1] == "none" and not ocr[n]:
                                states[n - 1] = "ok"
                        old_index = index.model_copy(update={"states": states})
                    old = assemble_slots(meta, chapter, old_slices, old_index, ns, ocr)
                    latest = assemble_slots(meta, chapter, slices, index, ns, ocr)
                    if [
                        item.id for item in old if isinstance(item, SegmentSlot)
                    ] != tracked:
                        yield _event("invalidate", {"render_gen": state.render_gen})
                        return
                    try:
                        changes = compute_slot_diff(
                            old, latest, item_renderer(meta, chapter, slices, index, ns)
                        )
                    except ValueError:
                        yield _event("invalidate", {"render_gen": state.render_gen})
                        return
                    if changes:
                        tracked = [
                            item.id for item in latest if isinstance(item, SegmentSlot)
                        ]
                        yield _event(
                            "unlock", {"batches": [asdict(batch) for batch in changes]}
                        )
                    try:
                        await asyncio.wait_for(dirty.wait(), 10)
                    except TimeoutError:
                        yield ": heartbeat\n\n"
            finally:
                scheduler.unsubscribe(doc_id, dirty)
                if client_id:
                    scheduler.detached(doc_id, client_id)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )

    @app.get("/api/settings")
    def get_settings():
        return describe_settings()

    @app.post("/api/settings")
    async def settings(request: Request):
        # FastAPI validation errors can echo a submitted credential.
        try:
            body = SettingsUpdate.model_validate(await request.json())
        except ValueError:
            raise HTTPException(422, "引擎设置无效") from None
        provider = PROVIDERS.get(body.provider)
        if not provider or (
            body.default_engine is not None and body.default_engine not in ENGINE_NAMES
        ):
            raise HTTPException(422, "未知引擎")
        async with mutations:
            config = load_config(root)
            old = provider.settings(config)
            try:
                candidate = body.apply(old, provider.max_concurrency_limit)
                if (
                    security.private
                    and candidate.enabled
                    and body.model_fields_set - {"provider", "default_engine"}
                ):
                    await anyio.to_thread.run_sync(
                        registry.resolver, candidate.base_url
                    )
                before = engine_for(root, "")
                if (
                    body.default_engine is None
                    and before is None
                    and provider.ready(candidate)
                ):
                    body = body.model_copy(update={"default_engine": body.provider})
                value = update_settings(
                    root, body, provider.defaults(), provider.max_concurrency_limit
                )
            except (ValueError, OSError):
                raise HTTPException(422, "解析端点或并发数无效") from None
            remote = provider.settings(value)
            revoked_pinned = 0
            if old.dispatch_identity() != remote.dispatch_identity():
                revoked_pinned = scheduler.revoke_remote_jobs(
                    provider.build(old, None).info.namespace
                )
            if (
                old.max_concurrency != remote.max_concurrency
                or old.base_url != remote.base_url
            ):
                scheduler.set_remote_capacity(
                    provider.build(remote, None).info.namespace, remote.max_concurrency
                )
            invalidate_defaults(before, engine_for(root, ""))
            return {
                **describe_settings(value),
                "revoked_pinned_jobs": revoked_pinned,
                "doc_engine_summary": doc_engine_summary(value.default_engine),
            }

    def invalidate_defaults(before, after):
        def capabilities(spec):
            return (
                (spec.info.namespace, spec.info.supports_ocr) if spec else ("", False)
            )

        if capabilities(before) != capabilities(after):
            enabling_first = before is None and after is not None
            for path in root.glob("*/meta.json"):
                directory, doc_id = path.parent, path.parent.name
                if not re.fullmatch("[a-f0-9]{12}", doc_id):
                    continue
                with scheduler.document_lock(doc_id):
                    if doc_id in scheduler.tombstones or not path.is_file():
                        continue
                    meta = DocumentMeta.model_validate_json(path.read_bytes())
                    state = Store.read_state(directory)
                    pages = range(1, meta.page_count + 1)
                    before_ctx = page_context(directory, pages, state, before)
                    after_ctx = page_context(directory, pages, state, after)
                    if before_ctx == after_ctx:
                        continue
                    if enabling_first:
                        ns_after, _ocr_after = after_ctx
                        ns_before, _ocr_before = before_ctx
                        index = load_textlayer(directory)
                        changed = [
                            n
                            for n in pages
                            if ns_before[n] != ns_after[n]
                            or _ocr_before[n] != _ocr_after[n]
                        ]
                        has_slice = any(
                            ns_after[n]
                            and (
                                directory
                                / "engines"
                                / ns_after[n]
                                / "slices"
                                / f"p{n:04}.json"
                            ).is_file()
                            for n in changed
                        )
                        has_scanned_slot_change = bool(
                            index
                            and any(
                                index.states[n - 1] == "none"
                                and _ocr_before[n] != _ocr_after[n]
                                for n in changed
                            )
                        )
                        if not has_slice and not has_scanned_slot_change:
                            scheduler.notify(doc_id)
                            continue
                    Store.update_state(
                        directory,
                        lambda state: setattr(
                            state, "render_gen", state.render_gen + 1
                        ),
                    )
                scheduler.notify(doc_id)

    @app.post("/api/settings/test-engine")
    def engine_test(body: EngineTest | None = None):
        config = load_config(root)
        provider = PROVIDERS.get(
            body.provider
            if body and body.provider is not None
            else config.default_engine
        )
        if provider is None:
            raise HTTPException(422, "请选择远程引擎")
        remote = provider.settings(config)
        if provider.requires_api_key and not (remote.api_key or "").strip():
            raise HTTPException(422, "请先保存 API 密钥")
        parser = provider.build(remote, registry.resolver)
        try:
            if (
                isinstance(parser, RemoteParser)
                and type(parser).test_connection is RemoteParser.test_connection
            ):
                ok, reason, message = parser.probe_connection()
            else:
                ok, message = parser.test_connection()
                reason = "ok" if ok else "invalid_response"
            return {"ok": ok, "reason": reason, "message": message}
        except (ProbeEndpointError, ValueError):
            raise HTTPException(422, "测试端点或返回结果无效") from None
        except Exception:
            raise HTTPException(502, "无法连接解析引擎") from None

    def check_asset(doc_id: str, directory: Path) -> None:
        if doc_id in scheduler.tombstones or not (directory / "meta.json").is_file():
            raise HTTPException(404)

    def asset_commit(doc_id: str, directory: Path, action: Callable[[], None]) -> None:
        with scheduler.document_lock(doc_id):
            check_asset(doc_id, directory)
            action()

    @app.get("/assets/{doc_id}/pages/{page}")
    async def original(
        doc_id: str,
        page: int,
        request: Request,
        tier: Literal["std", "med", "hq"] = "std",
        r: int = Query(1, ge=1),
    ):
        directory, meta = doc(doc_id)
        checked_page(meta, page)
        headers = {"Cache-Control": "private, max-age=31536000, immutable"}

        async def check_connected() -> None:
            if await request.is_disconnected() or request.scope.get(
                "readweb.asset_disconnected"
            ):
                raise HTTPException(499)

        async def check_active() -> None:
            await check_connected()
            check_asset(doc_id, directory)

        def render_standard() -> Path:
            anyio.from_thread.run(check_connected)
            return page_image(
                directory, page, lambda action: asset_commit(doc_id, directory, action)
            )

        try:
            if tier != "std":
                data = await anyio.to_thread.run_sync(
                    detail_page_webp,
                    directory,
                    page,
                    tier,
                    lambda: anyio.from_thread.run(check_active),
                    limiter=hq_render_limiter,
                    abandon_on_cancel=True,
                )
                await check_active()
                return Response(data, media_type="image/webp", headers=headers)
            path = await anyio.to_thread.run_sync(
                render_standard, limiter=render_limiter, abandon_on_cancel=True
            )
        except (FileNotFoundError, PdfiumError):
            raise HTTPException(404) from None
        return FileResponse(path, media_type="image/webp", headers=headers)

    @app.get("/assets/{doc_id}/{namespace}/{kind}/{name}")
    def crop(doc_id: str, namespace: str, kind: str, name: str, v: str | None = None):
        directory, meta = doc(doc_id)
        if not re.fullmatch(r"[\w.-]+@[\w.-]+-[a-f0-9]{8}", namespace):
            raise HTTPException(404)
        engine = directory / "engines" / namespace
        match = re.fullmatch(r"p(\d{4,8})-b\d{2,}", name.removesuffix(".webp"))
        if not match or kind not in {"held", "block", "crops"}:
            raise HTTPException(404)
        page = int(match[1])
        checked_page(meta, page)
        key = name.removesuffix(".webp")
        target = engine / "crops" / (key + ".webp")
        if v or kind != "crops" or not target.exists():
            sl = load_ready_slice(engine, page)
            if sl is None:
                raise HTTPException(404)
            revision = slice_revision(sl)
            if v is not None and v != revision:
                raise HTTPException(404)
            b = next(
                (
                    b
                    for b in sl.blocks
                    if b.id == key
                    and (
                        kind == "held"
                        or (kind == "block" and b.type == "equation")
                        or (
                            kind == "crops"
                            and b.type in {"figure", "table", "fallback"}
                            and b.crop == name
                        )
                    )
                ),
                None,
            )
            if b is None or not b.bbox:
                raise HTTPException(404)
            if kind != "crops" or not target.exists():
                revised = f"{key}-{revision}.webp"
                target = engine / "crops" / revised
                if not target.exists():
                    try:

                        def save(action):
                            current = load_ready_slice(engine, page)
                            if current is None or slice_revision(current) != revision:
                                raise HTTPException(404)
                            action()

                        crop_page(
                            directory,
                            engine,
                            page,
                            key,
                            b.bbox,
                            revision,
                            lambda action: asset_commit(
                                doc_id, directory, lambda: save(action)
                            ),
                        )
                    except (FileNotFoundError, PdfiumError):
                        raise HTTPException(404) from None
        if not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, media_type="image/webp")

    return app
