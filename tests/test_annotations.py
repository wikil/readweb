"""Contracts for local, open annotations. Only synthetic metadata is used."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from fixtures.reader_toc import book

from readweb.app.web import create_app
from readweb.core import annotations as ann
from readweb.core.store import write_model

META = book()
SLUG = META.chapters[0].slug
DOC = META.doc_id
API = f"/api/docs/{DOC}/annotations"
ORIGIN = "http://localhost:5890"
NEW = dict(
    chapter_slug=SLUG,
    page_start=1,
    page_end=2,
    quote=dict(exact="Alpha\ufffc", exact_latex="Alpha $x$\r\n\n$$y$$"),
    note="示例",
)


def seed(root, doc=DOC):
    write_model(
        root / doc / "meta.json",
        META.model_copy(
            update={"doc_id": doc, "title": "读书 ../..\\bad\r\nX-Header: name%00"}
        ),
    )


@pytest.fixture
def client(tmp_path):
    seed(tmp_path)
    with TestClient(
        create_app(tmp_path), base_url=ORIGIN, headers={"Origin": ORIGIN}
    ) as c:
        yield c


def test_security(tmp_path, monkeypatch):
    monkeypatch.setenv("READWEB_AUTH_TOKEN", "test")
    seed(tmp_path)
    with TestClient(create_app(tmp_path, host="0.0.0.0"), base_url=ORIGIN) as c:
        for path in (API, API + "/export", "/api/annotations/export"):
            assert c.get(path).status_code == 401
        for method, suffix in [
            ("POST", ""),
            ("POST", "/import"),
            ("PATCH", "/ann_aabbccddeeff"),
            ("DELETE", "/ann_aabbccddeeff"),
        ]:
            assert (
                c.request(method, API + suffix, headers={"Origin": ORIGIN}).status_code
                == 401
            )
            assert (
                c.request(
                    method,
                    API + suffix,
                    headers={
                        "Origin": "http://elsewhere",
                        "Authorization": "Bearer test",
                    },
                ).status_code
                == 403
            )


def test_tombstone_and_missing_meta(client, tmp_path):
    item = client.post(API, json=NEW).json()
    backup = client.get(API + "/export?format=json").json()
    deleted = client.delete(f"/api/docs/{DOC}")
    assert deleted.status_code == 200
    for _ in range(2):
        assert client.post(API, json=NEW).status_code == 404
        assert client.post(API + "/import", json=backup).status_code == 404
        assert (
            client.patch(
                API + "/" + item["id"], json={"expected_rev": 1, "note": "late"}
            ).status_code
            == 404
        )
        assert client.delete(API + "/" + item["id"]).status_code == 404
        assert not (tmp_path / DOC).exists()
        client.app.state.scheduler.tombstones.discard(DOC)


def test_concurrent(client):
    with ThreadPoolExecutor(max_workers=16) as pool:
        replies = list(
            pool.map(
                lambda n: client.post(API, json={**NEW, "note": str(n)}), range(50)
            )
        )
    assert all(r.status_code == 201 for r in replies)
    data = client.get(API).json()
    assert data["total"] == 50
    assert len({a["id"] for a in data["annotations"]}) == 50
    assert {int(a["note"]) for a in data["annotations"]} == set(range(50))


def test_crud(client):
    item = client.post(API, json=NEW).json()
    assert item["rev"] == 1 and item["updated_at"] == item["created_at"]
    assert item["quote"]["exact_text"] is None
    path = API + "/" + item["id"]
    for url in (API, API + "/export"):
        assert client.get(url + "?chapter=unknown").status_code == 404
    assert client.get(API + "?chapter=" + META.chapters[1].slug).json() == dict(
        total=1, annotations=[]
    )
    tag = client.get(API).headers["etag"]
    headers = {"If-None-Match": tag}
    assert client.get(API, headers=headers).status_code == 304
    for invalid in (
        {"note": "missing rev"},
        {"expected_rev": 1, "page_start": 2},
        {"expected_rev": 1, "color": None},
        {"expected_rev": 1, "note": "x" * 20001},
    ):
        assert client.patch(path, json=invalid).status_code == 422
    patch = {"expected_rev": 1, "color": "pink", "note": "new"}
    assert client.patch(path, json=patch).json()["rev"] == 2
    assert client.patch(path, json=patch).status_code == 409
    assert client.get(API, headers=headers).json()["annotations"][0]["note"] == "new"
    assert client.delete(path).status_code == 200
    assert client.delete(path).status_code == 404
    assert client.get(API).json()["total"] == 0
    assert client.patch(API + "/ann_X", json=patch).status_code == 422
    assert client.delete(API + "/ann_123").status_code == 422


def test_validation(client):
    for changes in (
        dict(page_start=0),
        dict(page_end=4),
        dict(page_start=3),
        dict(page_start=True),
        dict(chapter_slug="unknown"),
        dict(rev=7),
        dict(color="red"),
        dict(quote={**NEW["quote"], "prefix": "x" * 129}),
        dict(target={"page_offset": -1}),
        dict(note="a" * 20001),
    ):
        assert client.post(API, json={**NEW, **changes}).status_code == 422
    assert client.post(API, json={**NEW, "note": "中" * 18000}).status_code == 413
    item = client.post(API, json=NEW).json()
    for method, path, limit in [
        ("POST", API, ann.MAX_BODY),
        ("PATCH", API + "/" + item["id"], ann.MAX_BODY),
        ("POST", API + "/import", ann.MAX_FILE),
    ]:
        assert (
            client.request(method, path, content=iter([b" " * limit, b"x"])).status_code
            == 413
        )


def test_import_limits_atomic(client, tmp_path):
    item = client.post(API, json=NEW).json()
    backup = client.get(API + "/export?format=json").json()
    path = tmp_path / DOC / "annotations.json"
    original = path.read_bytes()

    def upload(count, **change):
        rows = [{**item, "id": f"ann_{n:012x}", **change} for n in range(count)]
        return client.post(API + "/import", json={**backup, "annotations": rows})

    assert upload(1, note="中" * 18000).status_code == 413
    for change in [
        dict(page_end=4),
        dict(id="bad"),
        dict(note="a" * 20001),
        dict(chapter_slug="invalid"),
    ]:
        assert upload(1, **change).status_code == 422
    assert upload(5000).status_code == 413
    assert path.read_bytes() == original
    # Each import fits the body limit. Only the merged store exceeds 8 MiB.
    assert upload(410, note="x" * 19800).status_code == 200
    before = path.read_bytes()
    assert upload(25, note="z" * 19800, id="ann_bbbbbbbbbbbb").status_code == 422
    assert (
        client.post(
            API + "/import",
            json={
                **backup,
                "annotations": [
                    {**item, "id": f"ann_c{n:011x}", "note": "y" * 19800}
                    for n in range(20)
                ],
            },
        ).status_code
        == 413
    )
    assert path.read_bytes() == before


def test_markdown_order_missing_offsets_and_unknown_chapter(client):
    for note, offset in [
        ("missing1", None),
        ("later", 10),
        ("missing2", None),
        ("first", 0),
    ]:
        data = {**NEW, "note": note, "target": {"page_offset": offset}}
        assert client.post(API, json=data).status_code == 201
    md = client.get(API + "/export?format=markdown").text
    assert (
        md.index("first")
        < md.index("later")
        < md.index("missing1")
        < md.index("missing2")
    )

    backup = ann.Backup.model_validate_json(
        client.get(API + "/export?format=json").content
    )
    backup.annotations[0].chapter_slug = "retired"
    md = backup.markdown(META, None)
    assert md.index("missing2") < md.index("missing1")


def test_exports_and_merge(client):
    item = client.post(API, json=NEW).json()
    url = API + "/export"
    md = client.get(url + "?format=markdown&chapter=" + SLUG)
    assert "> Alpha $x$\n> \n> $$y$$" in md.text
    assert ORIGIN + f"/read/{DOC}/{SLUG}#ann-" + item["id"] in md.text
    assert ORIGIN not in client.get(url + "?include_links=false").text
    for fmt in ("markdown", "json"):
        disp = client.get(url + "?format=" + fmt).headers["content-disposition"]
        assert disp.startswith("attachment; filename*=UTF-8''") and "%E8%AF%BB" in disp
        assert all(ch not in disp for ch in "\r\n/\\")
    data = client.get(url + "?format=json").json()
    assert data["schema_version"] == "1" and data["doc_sha256"] == META.sha256
    assert data["annotations"] == [item]
    path = API + "/import"
    assert client.post(path, json=data).json() == dict(
        imported=0, updated=0, skipped=1, conflicts=0
    )
    data["doc_sha256"] = "a" * 64
    mismatch = client.post(path, json=data)
    assert (
        mismatch.status_code == 409
        and mismatch.json()["detail"]["received"] == "a" * 64
    )
    client.delete(API + "/" + item["id"])
    assert (
        client.post(path + "?allow_hash_mismatch=true", json=data).json()["imported"]
        == 1
    )
    data["doc_sha256"] = META.sha256
    incoming = data["annotations"][0]
    incoming["note"] = "changed"
    assert client.post(path, json=data).json()["conflicts"] == 1
    assert client.post(path + "?conflict=newer", json=data).json()["skipped"] == 1
    incoming["updated_at"] = "2099-01-01T00:00:00Z"
    assert client.post(path + "?conflict=newer", json=data).json()["updated"] == 1
    incoming["note"] = "replace"
    assert client.post(path + "?conflict=overwrite", json=data).json()["updated"] == 1
    assert client.post(path + "?conflict=overwrite", json=data).json()["skipped"] == 1
    assert client.get(API).json()["annotations"][0]["note"] == "replace"


def test_zip(client, tmp_path):
    client.post(API, json=NEW)
    for doc in ("a" * 12, "b" * 12):
        seed(tmp_path, doc)
        (tmp_path / doc / "source.pdf").write_bytes(b"private")
        ann.AnnotationStore().save(tmp_path / doc, META)
    client.post(API.replace(DOC, "a" * 12), json=NEW)
    client.app.state.scheduler.tombstones.add("a" * 12)
    archive = ZipFile(BytesIO(client.get("/api/annotations/export").content))
    assert len(archive.namelist()) == 3 and "manifest.json" in archive.namelist()
    for name in archive.namelist():
        assert ".." not in name and "\\" not in name and not name.startswith("/")
        if name != "manifest.json":
            assert name.startswith(("json/" + DOC + "-", "markdown/" + DOC + "-"))
            assert name.count("/") == 1 and name.endswith((".md", ".json"))
        if name.startswith("json/"):
            assert (
                client.post(API + "/import", content=archive.read(name)).json()[
                    "skipped"
                ]
                == 1
            )
