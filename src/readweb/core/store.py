import os
import shutil
import tempfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from hashlib import file_digest
from pathlib import Path

from filelock import FileLock
from pydantic import BaseModel

from .models import DocumentMeta, DocumentState


@contextmanager
def atomic_target(path: Path) -> Generator[Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    os.close(fd)
    temp = Path(name)
    try:
        yield temp
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def write_model(path: Path, model: BaseModel) -> None:
    with atomic_target(path) as temp:
        temp.write_text(model.model_dump_json(), encoding="utf-8")


class Store:
    def __init__(self, root: Path):
        self.root = root

    def import_pdf(
        self, source: Path, probe: Callable[[Path, str, str], DocumentMeta]
    ) -> tuple[Path, DocumentMeta]:
        with source.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        directory = self.root / digest[:12]
        directory.mkdir(parents=True, exist_ok=True)
        with FileLock(directory / ".import.lock"):
            meta_path = directory / "meta.json"
            if meta_path.exists():
                meta = DocumentMeta.model_validate_json(meta_path.read_bytes())
                if meta.sha256 != digest:
                    raise ValueError("Document identifier collision")
            else:
                target = directory / "source.pdf"
                with atomic_target(target) as temp:
                    shutil.copyfile(source, temp)
                    with temp.open("rb") as copy:
                        if file_digest(copy, "sha256").hexdigest() != digest:
                            raise ValueError("Source changed during import")
                    meta = probe(temp, digest, source.stem)
                write_model(meta_path, meta)
        return directory, meta

    @staticmethod
    def activate(directory: Path, namespace: str) -> None:
        write_model(directory / "state.json", DocumentState(active_engine=namespace))
