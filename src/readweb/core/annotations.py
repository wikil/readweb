"""Open annotation format, per-book atomic persistence and portable exports."""

import json
import re
import secrets
from collections.abc import Iterable
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from .models import DocumentMeta
from .store import atomic_target

MAX_BODY = 128 * 1024
MAX_ITEM = 50 * 1024
MAX_FILE = 8 * 1024 * 1024
MAX_COUNT = 5000
ID_PATTERN = r"^ann_[a-f0-9]{12}$"
type AnnotationColor = Literal["yellow", "green", "blue", "pink"]
type Conflict = Literal["skip", "newer", "overwrite"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class QuoteSelector(Record):
    exact: str = Field(min_length=1, max_length=10_000)
    exact_text: str | None = Field(default=None, max_length=20_000)
    exact_latex: str = Field(min_length=1, max_length=20_000)
    prefix: str = Field(default="", max_length=128)
    suffix: str = Field(default="", max_length=128)


class TargetHint(Record):
    page_offset: int | None = Field(default=None, ge=0)
    start_block_id: str | None = Field(default=None, max_length=64)


class NewAnnotation(Record):
    chapter_slug: str
    page_start: int = Field(ge=1)
    page_end: int = Field(ge=1)
    color: AnnotationColor = "yellow"
    quote: QuoteSelector
    target: TargetHint = Field(default_factory=TargetHint)
    note: str = Field(default="", max_length=20_000)


class Annotation(NewAnnotation):
    id: str = Field(pattern=ID_PATTERN)
    anchor_version: Literal["1"] = "1"
    rev: int = Field(default=1, ge=1)
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @classmethod
    def create(cls, data: NewAnnotation) -> "Annotation":
        now = datetime.now(UTC)
        return cls(
            **data.model_dump(),
            id="ann_" + secrets.token_hex(6),
            created_at=now,
            updated_at=now,
        )


class Patch(Record):
    expected_rev: int = Field(ge=1)
    color: AnnotationColor | None = None
    note: str | None = Field(default=None, max_length=20_000)

    @model_validator(mode="after")
    def nonempty(self) -> "Patch":
        keys = self.model_fields_set - {"expected_rev"}
        if not keys or any(getattr(self, key) is None for key in keys):
            raise ValueError("需要颜色或笔记")
        return self

    def apply(self, item: Annotation) -> Annotation:
        changes = self.model_dump(exclude={"expected_rev"}, exclude_unset=True)
        return item.model_copy(
            update={**changes, "rev": item.rev + 1, "updated_at": datetime.now(UTC)}
        )


class LimitExceeded(ValueError):
    pass


def validate_items(meta: DocumentMeta, items: list[Annotation]) -> None:
    if len(items) > MAX_COUNT:
        raise LimitExceeded("每本书最多 5,000 条批注")
    chapters = {c.slug: c for c in meta.chapters}
    ids: set[str] = set()
    for item in items:
        ch = chapters.get(item.chapter_slug)
        if (
            not ch
            or not ch.start_page <= item.page_start <= item.page_end <= ch.end_page
        ):
            raise ValueError("批注页码不在指定章节内")
        if item.id in ids:
            raise ValueError("批注 ID 重复")
        ids.add(item.id)
        if len(item.model_dump_json().encode()) > MAX_ITEM:
            raise LimitExceeded("单条批注不能超过 50 KB")


class AnnotationStore(Record):
    schema_version: Literal["1"] = "1"
    annotations: list[Annotation] = Field(default_factory=list[Annotation])

    @classmethod
    def read(cls, directory: Path) -> "AnnotationStore":
        try:
            data = (directory / "annotations.json").read_bytes()
        except FileNotFoundError:
            return cls()
        if len(data) > MAX_FILE:
            raise LimitExceeded("批注文件超过 8 MB")
        return cls.model_validate_json(data)

    def save(self, directory: Path, meta: DocumentMeta) -> None:
        validate_items(meta, self.annotations)
        data = self.model_dump_json().encode()
        # Leave enough room for the export envelope to pass the import body cap.
        if len(data) > MAX_FILE or (
            len(data) > MAX_FILE - 2048
            and len(self.export(meta).model_dump_json().encode()) > MAX_FILE
        ):
            raise LimitExceeded("单书批注备份不能超过 8 MB")
        with atomic_target(directory / "annotations.json") as temp:
            temp.write_bytes(data)

    def selected(self, chapter: str | None) -> list[Annotation]:
        return [
            a for a in self.annotations if chapter is None or a.chapter_slug == chapter
        ]

    def export(self, meta: DocumentMeta, chapter: str | None = None) -> "Backup":
        return Backup(
            schema_version="1",
            exported_at=datetime.now(UTC),
            doc_id=meta.doc_id,
            doc_sha256=meta.sha256,
            doc_title=meta.title,
            annotations=self.selected(chapter),
        )

    def merge(
        self, meta: DocumentMeta, incoming: list[Annotation], conflict: Conflict
    ) -> dict[str, int]:
        # Validate skipped entries too. Never partially apply a malformed backup.
        validate_items(meta, incoming)
        by_id = {a.id: a for a in self.annotations}
        counts = dict(imported=0, updated=0, skipped=0, conflicts=0)
        for a in incoming:
            old = by_id.get(a.id)
            if old is None:
                by_id[a.id] = a
                counts["imported"] += 1
            elif a.model_copy(update={"rev": old.rev}) == old:
                counts["skipped"] += 1
            else:
                counts["conflicts"] += 1
                if conflict == "overwrite" or (
                    conflict == "newer" and a.updated_at > old.updated_at
                ):
                    by_id[a.id] = a.model_copy(update={"rev": max(a.rev, old.rev + 1)})
                    counts["updated"] += 1
                else:
                    counts["skipped"] += 1
        self.annotations = list(by_id.values())
        return counts


class Backup(Record):
    schema_version: Literal["1"]
    exported_at: AwareDatetime
    doc_id: str = Field(pattern=r"^[a-f0-9]{12}$")
    doc_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    doc_title: str
    annotations: list[Annotation]

    def filename(self) -> str:
        title = re.sub(r"[^\w -]+", "_", self.doc_title).strip()[:56] or "ReadWeb"
        return f"{self.doc_id}-{title}"

    def markdown(self, meta: DocumentMeta, origin: str | None) -> str:
        order = {c.slug: i for i, c in enumerate(meta.chapters)}
        lines = ["# " + " ".join(meta.title.splitlines()), ""]
        for item in sorted(
            self.annotations,
            key=lambda a: (
                order.get(a.chapter_slug, len(order)),
                a.page_start,
                a.target.page_offset is None,
                a.target.page_offset or 0,
            ),
        ):
            pages = str(item.page_start)
            if item.page_end != item.page_start:
                pages += f"–{item.page_end}"
            heading = f"第 {pages} 页"
            if origin:
                url = f"{origin}/read/{self.doc_id}/{quote(item.chapter_slug, safe='')}#ann-{item.id}"
                heading = f"[{heading}]({url})"
            lines.extend([f"## {heading} · {item.color}", ""])
            lines.extend("> " + line for line in item.quote.exact_latex.splitlines())
            lines.append("")
            if item.note:
                lines.extend([item.note, ""])
        return "\n".join(lines)


def bookshelf_zip(books: Iterable[tuple[DocumentMeta, Backup]]) -> bytes:
    output = BytesIO()
    manifest: list[dict[str, str | int]] = []
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for meta, backup in books:
            name = backup.filename()
            data, notes = f"json/{name}.json", f"markdown/{name}.md"
            archive.writestr(data, backup.model_dump_json())
            archive.writestr(notes, backup.markdown(meta, None))
            manifest.append(
                dict(
                    doc_id=backup.doc_id,
                    doc_title=backup.doc_title,
                    doc_sha256=backup.doc_sha256,
                    count=len(backup.annotations),
                    json=data,
                    markdown=notes,
                )
            )
        archive.writestr(
            "manifest.json",
            json.dumps({"schema_version": "1", "books": manifest}, ensure_ascii=False),
        )
    return output.getvalue()
