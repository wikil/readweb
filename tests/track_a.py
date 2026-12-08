"""Run the local-only TNoC browser acceptance check against a temporary store."""

import argparse
import hashlib
import os
import socket
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch

import uvicorn
from phase2_replay import Replay, result

from readweb.adapters.pdf import textlayer
from readweb.adapters.pdf.adapter import probe
from readweb.app.web import create_app
from readweb.core.config import load_config
from readweb.core.models import RawBlock, RawLabel, TextRun


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", type=Path)
    parser.add_argument(
        "--chrome",
        type=Path,
        default=Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    )
    args = parser.parse_args()
    source = args.pdf.resolve()
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    meta = probe(source, digest, "Track A")
    assert meta.page_count == 1004
    chapter = max(meta.chapters, key=lambda ch: ch.end_page - ch.start_page)
    split_chapter = meta.chapters[4]
    tmp = Path("tmp").resolve()
    tmp.mkdir(exist_ok=True)

    def recognize(_, n, attempt):
        sleep(1.5 if n == chapter.start_page and attempt == 1 else 0.55)
        if n == split_chapter.start_page:
            page = result(n, "Synthetic closing paragraph for the previous chapter.")
            page.blocks.append(
                RawBlock(
                    label=RawLabel.SECTION_HEADER,
                    bbox=(0.12, 0.45, 0.85, 0.50),
                    runs=[
                        TextRun(text=split_chapter.start_heading or split_chapter.title)
                    ],
                )
            )
            return page
        return result(
            n, "This is synthetic replay text for the local reading acceptance test."
        )

    replay = Replay(recognize)
    external = []
    original_connect = socket.socket.connect
    sample_time = []
    original_sample = textlayer.sample_chapter_languages

    def measure_sample(*args, **kwargs):
        start = monotonic()
        languages = original_sample(*args, **kwargs)
        sample_time.append((monotonic() - start) * 1000)
        return languages

    def loopback_only(sock, address):
        if isinstance(address, tuple) and address[0] not in {"127.0.0.1", "::1"}:
            external.append(address[0])
            raise AssertionError("Track A blocked an external network connection")
        return original_connect(sock, address)

    with (
        TemporaryDirectory(dir=tmp, prefix="readweb-track-a-") as work,
        socket.socket() as listener,
    ):
        root = Path(work) / "store"
        assert not load_config(root).oxr.enabled
        app = create_app(root, resolve_engine=replay.resolve)

        @app.get("/__track_a")
        def status():
            with replay.lock:
                return {
                    "timeline": replay.timeline[:],
                    "remote_enabled": load_config(root).oxr.enabled,
                }

        class Server(uvicorn.Server):
            async def shutdown(self, sockets=None):
                app.state.scheduler.request_shutdown()
                await super().shutdown(sockets=sockets)

        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                timeout_graceful_shutdown=3,
                access_log=False,
            )
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        with (
            patch.object(socket.socket, "connect", loopback_only),
            patch.object(textlayer, "sample_chapter_languages", measure_sample),
        ):
            thread.start()
            deadline = monotonic() + 5
            while not server.started and monotonic() < deadline:
                sleep(0.01)
            assert server.started
            try:
                subprocess.run(
                    [
                        "node",
                        "tests/track_a_browser.mjs",
                        f"http://127.0.0.1:{port}",
                        str(source),
                        str(root),
                        str(args.chrome),
                        work,
                        meta.doc_id,
                        chapter.slug,
                    ],
                    check=True,
                    timeout=65,
                    env={**os.environ, "NO_PROXY": "127.0.0.1"},
                )
            finally:
                server.should_exit = True
                thread.join(8)
            assert not external and not thread.is_alive()
    with source.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == digest
    assert len(sample_time) == 1
    print(f"first_screen_language_sampling_ms={sample_time[0]:.1f}")
    print("network_requests=0 remote_enabled=false source_sha256_unchanged=true")


if __name__ == "__main__":
    main()
