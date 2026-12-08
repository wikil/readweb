import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from readweb.adapters.pdf.adapter import crop_page, page_image
from readweb.core.models import DocumentMeta, Slice
from readweb.renderer.render import chapter_html, env


def create_app(root: Path) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None)
    app.mount(
        "/static",
        StaticFiles(directory=Path(__file__).resolve().parents[1] / "renderer/static"),
        name="static",
    )

    def doc(doc_id):
        if not re.fullmatch("[a-f0-9]{12}", doc_id):
            raise HTTPException(404)
        directory = root / doc_id
        path = directory / "meta.json"
        if not path.is_file():
            raise HTTPException(404)
        return directory, DocumentMeta.model_validate_json(path.read_bytes())

    @app.get("/", response_class=HTMLResponse)
    def library():
        docs = [
            DocumentMeta.model_validate_json(p.read_bytes())
            for p in sorted(root.glob("*/meta.json"))
        ]
        return env.get_template("library.html").render(documents=docs)

    @app.get("/read/{doc_id}", response_class=HTMLResponse)
    def contents(doc_id: str):
        _, meta = doc(doc_id)
        return env.get_template("contents.html").render(meta=meta)

    @app.get("/read/{doc_id}/{slug}", response_class=HTMLResponse)
    def read(doc_id: str, slug: str):
        directory, meta = doc(doc_id)
        chapter = next((c for c in meta.chapters if c.slug == slug), None)
        if not chapter:
            raise HTTPException(404)
        return chapter_html(directory, meta, chapter)

    @app.get("/assets/{doc_id}/pages/{page}")
    def original(doc_id: str, page: int):
        directory, meta = doc(doc_id)
        if not 1 <= page <= meta.page_count:
            raise HTTPException(404)
        return FileResponse(page_image(directory, page), media_type="image/webp")

    @app.get("/assets/{doc_id}/{namespace}/{kind}/{name}")
    def crop(doc_id: str, namespace: str, kind: str, name: str):
        directory, meta = doc(doc_id)
        if not re.fullmatch(r"[\w.-]+@[\w.-]+-[a-f0-9]{8}", namespace):
            raise HTTPException(404)
        engine = directory / "engines" / namespace
        match = re.fullmatch(r"p(\d{4,})-b\d{2,}", name.removesuffix(".webp"))
        if not match:
            raise HTTPException(404)
        if kind in {"held", "block"}:
            page = int(match[1])
            sp = engine / "slices" / f"p{page:04}.json"
            if not sp.exists():
                raise HTTPException(404)
            sl = Slice.model_validate_json(sp.read_bytes())
            allowed = {"paragraph"} if kind == "held" else {"paragraph", "equation"}
            b = next((b for b in sl.blocks if b.id == name and b.type in allowed), None)
            if not b or not b.bbox:
                raise HTTPException(404)
            if not (engine / "crops" / (name + ".webp")).exists():
                crop_page(directory, engine, page, name, b.bbox)
            name += ".webp"
        elif kind != "crops" or not name.endswith(".webp"):
            raise HTTPException(404)
        target = engine / "crops" / name
        if not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, media_type="image/webp")

    return app
