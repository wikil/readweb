"""Document-scoped cursor queues, page generations and atomic cache commits."""

import asyncio
import logging
import os
import shutil
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from random import uniform
from tempfile import TemporaryDirectory
from threading import RLock
from time import monotonic
from uuid import uuid4
from weakref import WeakValueDictionary

from anyio import from_thread
from filelock import FileLock

from readweb.adapters.pdf.adapter import ScanCancelled
from readweb.adapters.pdf.links import LinkIndex
from readweb.adapters.pdf.plugin_base import EngineUnavailable, PdfParserPlugin
from readweb.adapters.pdf.textlayer import TextLayerIndex
from readweb.adapters.pdf.textlayer import load as load_textlayer
from readweb.core.models import (
    NONTERMINAL_ERRORS,
    DocumentMeta,
    DocumentState,
    EngineInfo,
    PageResult,
    Slice,
)
from readweb.core.store import Store, load_ready_slice, write_model

from . import normalize as norm
from .parse import IndexBuild, current_index_build, start_indexes

log = logging.getLogger(__name__)

REMOTE_LIMIT = 16

type PageKey = tuple[str, str, int]
type Rank = tuple[int, int, int]


@dataclass(frozen=True)
class EngineSpec:
    info: EngineInfo
    factory: Callable[[], PdfParserPlugin] | None
    allow_background_p2: bool = False
    async_parse: Callable[[Path, int], Awaitable[PageResult]] | None = None


type ResolveEngine = Callable[[Path, str], EngineSpec | None]


@dataclass
class Job:
    directory: Path
    meta: DocumentMeta
    engine: EngineSpec
    page: int
    generation: int
    force: bool = False
    owners: dict[str, Rank] = field(default_factory=dict[str, Rank])
    pinned: Rank | None = None
    attempts: int = 0
    rate_limits: int = 0
    due: float = 0

    @property
    def key(self) -> PageKey:
        return self.meta.doc_id, self.engine.info.namespace, self.page

    @property
    def rank(self) -> Rank:
        values = list(self.owners.values())
        if self.pinned is not None:
            values.append(self.pinned)
        return min(values, default=(9, 0, 0))


@dataclass
class Recovery:
    capacity: int = 1
    successes: int = 0


@dataclass(frozen=True)
class Outcome:
    raw: PageResult | None = None
    state: str = ""
    committed: bool = False


@dataclass(frozen=True)
class CursorPage:
    engine: EngineSpec
    page: int
    priority: int
    position: int
    ready: bool


def cursor_order(
    page: int, start: int, end: int, index: TextLayerIndex | None
) -> Iterable[tuple[int, int]]:
    hints = index.starts_continuation if index else []
    previous_first = page <= len(hints) and hints[page - 1]
    neighbors = (page - 1, page + 1) if previous_first else (page + 1, page - 1)
    for n in (page, *neighbors):
        if start <= n <= end:
            yield 0, n
    for n in range(page + 2, min(end, page + 5) + 1):
        yield 1, n


class CursorScheduler:
    def __init__(
        self, root: Path, resolve_engine: ResolveEngine, *, retry_delay: float = 0.5
    ):
        self.root = root
        self.resolve_engine = resolve_engine
        self.retry_delay = retry_delay
        self.guard = RLock()
        self.document_locks = WeakValueDictionary[str, RLock]()
        self.tombstones: set[str] = set()
        self.generations: dict[PageKey, int] = {}
        self.blocked: set[PageKey] = set()
        self.pending: dict[PageKey, Job] = {}
        self.active: dict[tuple[PageKey, int], Job] = {}
        self.status: dict[PageKey, str] = {}
        self.recovery: dict[str, Recovery] = {}
        self.cooldown: dict[str, float] = {}
        self.engine_config_errors: dict[str, float] = {}
        self.remote_capacity: dict[str, int] = {}
        self.builds: dict[str, asyncio.Task[None]] = {}
        self.trash: set[asyncio.Task[None]] = set()
        self.watchers: dict[str, set[asyncio.Event]] = {}
        self.expiry: dict[tuple[str, str], asyncio.TimerHandle] = {}
        self.clients: dict[tuple[str, str], int] = {}
        self.clock = 0
        self.wakeup = asyncio.Event()
        self.closed = False
        self.runner: asyncio.Task[None] | None = None
        self.tasks: dict[tuple[PageKey, int], asyncio.Task[None]] = {}
        self.remote_pool = ThreadPoolExecutor(
            max_workers=REMOTE_LIMIT, thread_name_prefix="readweb-remote"
        )
        self.local_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="readweb-local"
        )
        self.local_plugin: tuple[str, PdfParserPlugin] | None = None
        self.local_idle: asyncio.TimerHandle | None = None

    def document_lock(self, doc_id: str) -> RLock:
        with self.guard:
            lock = self.document_locks.get(doc_id)
            if lock is None:
                lock = self.document_locks[doc_id] = RLock()
            return lock

    def notify(self, doc_id: str) -> None:
        for event in self.watchers.get(doc_id, ()):
            event.set()

    def subscribe(self, doc_id: str) -> asyncio.Event:
        event = asyncio.Event()
        self.watchers.setdefault(doc_id, set()).add(event)
        return event

    def unsubscribe(self, doc_id: str, event: asyncio.Event) -> None:
        watchers = self.watchers.get(doc_id)
        if watchers is not None:
            watchers.discard(event)
            if not watchers:
                self.watchers.pop(doc_id, None)

    def attached(self, doc_id: str, client: str) -> None:
        key = doc_id, client
        self.clients[key] = self.clients.get(key, 0) + 1
        if timer := self.expiry.pop(key, None):
            timer.cancel()

    def detached(self, doc_id: str, client: str) -> None:
        key = doc_id, client
        count = self.clients.get(key, 0)
        if count > 1:
            self.clients[key] = count - 1
        else:
            self.clients.pop(key, None)
            self.expire_cursor(doc_id, client)

    def expire_cursor(self, doc_id: str, client: str) -> None:
        key = doc_id, client
        if timer := self.expiry.pop(key, None):
            timer.cancel()
        self.expiry[key] = asyncio.get_running_loop().call_later(
            2, self._expire, doc_id, client
        )

    def _expire(self, doc_id: str, client: str) -> None:
        self.expiry.pop((doc_id, client), None)
        self._clear_cursor(doc_id, client)

    def _clear_cursor(self, doc_id: str, client: str) -> None:
        for key, job in list(self.pending.items()):
            if key[0] == doc_id:
                job.owners.pop(client, None)
                if not job.owners and job.pinned is None:
                    del self.pending[key]
                    self._release_staged_page(job)
                    self.notify(doc_id)
        for job in self.active.values():
            if job.meta.doc_id == doc_id:
                job.owners.pop(client, None)

    def index_document(self, directory: Path, meta: DocumentMeta) -> None:
        if self.closed or meta.doc_id in self.tombstones or meta.doc_id in self.builds:
            return
        handle = start_indexes(directory, meta)
        self.builds[meta.doc_id] = asyncio.create_task(
            self._watch_indexes(meta.doc_id, handle)
        )

    async def _watch_indexes(self, doc_id: str, build: IndexBuild) -> None:
        try:
            await build.wait_async()
        except ScanCancelled:
            pass
        except Exception:
            log.exception("Document index build failed for %s", doc_id)
        finally:
            self.builds.pop(doc_id, None)
            self.notify(doc_id)

    def _engine(self, directory: Path, ns: str, page: int) -> EngineSpec | None:
        spec = self.resolve_engine(directory, ns)
        if (spec is None or spec.info.namespace != ns) and ns:
            stored = Store.read_engine_info(directory, ns)
            if stored:
                location = directory / "engines" / ns
                if (
                    location / "raw" / f"p{page:04}.json"
                ).is_file() or load_ready_slice(location, page):
                    return EngineSpec(stored, None)
        return spec

    def begin_cursor(self, doc_id: str, client: str) -> None:
        if timer := self.expiry.pop((doc_id, client), None):
            timer.cancel()
        self._clear_cursor(doc_id, client)

    def cursor(
        self,
        directory: Path,
        meta: DocumentMeta,
        page: int,
        start: int,
        end: int,
    ) -> list[CursorPage]:
        """Prepare cursor jobs on a worker thread while API mutations are serialized."""
        state = Store.read_state(directory)
        if not state.active_engine and (default := self.resolve_engine(directory, "")):

            def activate(latest: DocumentState) -> None:
                if not latest.active_engine:
                    latest.active_engine = default.info.namespace

            state = Store.update_state(directory, activate)
        index = load_textlayer(directory)
        pages: list[CursorPage] = []
        overrides: dict[int, str] = {}

        def consider(
            spec: EngineSpec, number: int, priority: int, position: int
        ) -> bool:
            ready = self._cache_status(directory, spec, number)
            if ready is None:
                return False
            pages.append(CursorPage(spec, number, priority, position, ready))
            return not ready

        for position, (priority, number) in enumerate(
            cursor_order(page, start, end, index)
        ):
            spec = self._engine(directory, state.namespace_for(number), number)
            if spec:
                consider(spec, number, priority, position)
                if (
                    state.namespace_for(number)
                    and state.namespace_for(number) != spec.info.namespace
                ):
                    overrides[number] = spec.info.namespace
        spec = self._engine(directory, state.namespace_for(page), page)
        if spec and (not spec.info.remote or spec.allow_background_p2):
            for number in range(start, end + 1):
                candidate = self._engine(directory, state.namespace_for(number), number)
                if candidate and (
                    not candidate.info.remote or candidate.allow_background_p2
                ):
                    if consider(candidate, number, 2, number):
                        if (
                            state.namespace_for(number)
                            and state.namespace_for(number) != candidate.info.namespace
                        ):
                            overrides[number] = candidate.info.namespace
        else:
            for number in range(start, end + 1):
                namespace = state.namespace_for(number)
                if not namespace:
                    continue
                where = directory / "engines" / namespace
                if (where / "raw" / f"p{number:04}.json").is_file() and (
                    stored := Store.read_engine_info(directory, namespace)
                ):
                    consider(EngineSpec(stored, None), number, 2, number)
        if overrides:
            Store.update_state(
                directory, lambda latest: latest.page_overrides.update(overrides)
            )
        return pages

    def apply_cursor(
        self, directory: Path, meta: DocumentMeta, client: str, pages: list[CursorPage]
    ) -> None:
        self.clock += 1
        stamp = self.clock
        for item in pages:
            self._enqueue(
                directory,
                meta,
                item.engine,
                item.page,
                client=client,
                ready=item.ready,
                preserve_rank=item.priority == 2,
                rank=(item.priority, -stamp, item.position),
            )
        if not self.clients.get((meta.doc_id, client)):
            self.expire_cursor(meta.doc_id, client)

    def _cache_status(
        self, directory: Path, engine: EngineSpec, page: int
    ) -> bool | None:
        """Return cache readiness, or None when the page cannot be produced."""
        location = directory / "engines" / engine.info.namespace
        if (
            engine.factory is None
            and not (location / "raw" / f"p{page:04}.json").is_file()
        ):
            return None
        cached = load_ready_slice(location, page)
        return cached is not None and cached.normalizer_version == norm.VERSION

    def _enqueue(
        self,
        directory: Path,
        meta: DocumentMeta,
        engine: EngineSpec,
        page: int,
        *,
        ready: bool,
        client: str | None = None,
        force: bool = False,
        preserve_rank: bool = False,
        rank: Rank | None = None,
    ) -> bool:
        if self.closed or meta.doc_id in self.tombstones:
            return False
        ns = engine.info.namespace
        key = meta.doc_id, ns, page
        if (
            deadline := self.engine_config_errors.get(ns)
        ) is not None and deadline <= monotonic():
            self.clear_engine_config_error(ns)
        if client is not None and self.status.get(key) in {
            "transient_failed",
            "engine_config_error",
        }:
            return False
        with self.guard:
            if ready and key not in self.blocked:
                return False
            generation = self.generations.get(key, 0)
            if force:
                generation += 1
                self.generations[key] = generation
                self.blocked.add(key)
                self.pending.pop(key, None)
            self.status.pop(key, None)
            job = self.active.get((key, generation)) or self.pending.get(key)
            if job is None:
                job = self.pending[key] = Job(
                    directory,
                    meta,
                    engine,
                    page,
                    generation,
                    force or key in self.blocked,
                )
        if client is None and ns in self.engine_config_errors:
            self.clear_engine_config_error(ns)
        self.clock += 1
        rank = rank or (0, -self.clock, self.clock)
        if client is None:
            job.pinned = rank
        elif not preserve_rank or client not in job.owners:
            job.owners[client] = rank
        if self.runner is None:
            self.runner = asyncio.create_task(self._run())
        self.notify(meta.doc_id)
        self.wakeup.set()
        return True

    def reparse(
        self,
        directory: Path,
        meta: DocumentMeta,
        jobs: list[tuple[int, EngineSpec, bool]],
        overrides: dict[int, str],
        invalidate: bool,
    ) -> DocumentState:
        prepared: list[tuple[int, EngineSpec, bool, bool]] = []

        def apply() -> None:
            for n, spec, force, ready in reversed(prepared):
                self._enqueue(directory, meta, spec, n, force=force, ready=ready)
            self.notify(meta.doc_id)

        def change(state: DocumentState) -> None:
            state.page_overrides.update(overrides)
            if invalidate:
                state.render_gen += 1

        with self.document_lock(meta.doc_id):
            for n, spec, force in jobs:
                ready = False if force else self._cache_status(directory, spec, n)
                if ready is not None:
                    prepared.append((n, spec, force, ready))
                if (
                    force
                    and (
                        directory
                        / "engines"
                        / spec.info.namespace
                        / "slices"
                        / f"p{n:04}.json"
                    ).is_file()
                ):
                    invalidate = True
            state = Store.update_state(directory, change)
            from_thread.run_sync(apply)
        return state

    def _capacity(self, info: EngineInfo) -> int:
        limit = self.remote_capacity.get(info.namespace, info.max_concurrency)
        recovery = self.recovery.get(info.namespace)
        return min(limit, recovery.capacity) if recovery else limit

    def _backoff(self, job: Job, raw: PageResult) -> None:
        ns = job.engine.info.namespace
        # An untrusted Retry-After must not stall every book on this engine indefinitely.
        retry_after = raw.retry_after
        if retry_after is not None:
            retry_after = min(300.0, max(0.0, retry_after))
        if raw.error_kind == "rate_limited":
            job.rate_limits += 1
            retry = job.rate_limits <= 4
            # Default 5, 10, 20, 40 s plus jitter. Keep the injected test clock scale.
            delay = self.retry_delay * 10 * 2 ** min(job.rate_limits - 1, 3)
            delay = retry_after if retry_after is not None else delay * uniform(1, 1.25)
            if job.engine.info.remote:
                self.recovery[ns] = Recovery()
        else:
            job.attempts += 1
            retry = job.attempts <= 2
            delay = max(self.retry_delay * 2 ** (job.attempts - 1), retry_after or 0)
        job.due = monotonic() + delay
        self.cooldown[ns] = max(self.cooldown.get(ns, 0), job.due)
        # A preempted request still informs the engine, but must not block a revisit.
        if not job.owners and job.pinned is None:
            return
        if retry:
            self.pending[job.key] = job
        else:
            self.status[job.key] = "transient_failed"

    def _record_response(
        self, info: EngineInfo, raw: PageResult, started: float
    ) -> None:
        ns = info.namespace
        recovery = self.recovery.get(ns)
        if not recovery:
            return
        if raw.status != "ok":
            recovery.successes = 0
        elif started >= self.cooldown.get(ns, 0):
            # Only fresh requests dispatched after the engine cooldown count.
            recovery.successes += 1
            if recovery.successes >= 4:
                recovery.successes = 0
                recovery.capacity += 1
                if recovery.capacity >= self.remote_capacity.get(
                    ns, info.max_concurrency
                ):
                    del self.recovery[ns]

    def _eligible(self, job: Job, now: float) -> bool:
        info = job.engine.info
        if self._due(job) > now:
            return False
        if info.remote:
            others = [j for j in self.active.values() if j.engine.info.remote]
            return len(others) < REMOTE_LIMIT and sum(
                j.engine.info.namespace == info.namespace for j in others
            ) < self._capacity(info)
        return all(j.engine.info.remote for j in self.active.values())

    def _due(self, job: Job) -> float:
        ns = job.engine.info.namespace
        return max(
            job.due, self.cooldown.get(ns, 0), self.engine_config_errors.get(ns, 0)
        )

    async def _run(self) -> None:
        while not self.closed:
            now = monotonic()
            for ns, deadline in list(self.engine_config_errors.items()):
                if deadline <= now:
                    self.clear_engine_config_error(ns)
            self.wakeup.clear()
            for job in sorted(self.pending.values(), key=lambda j: j.rank):
                if not self._eligible(job, now):
                    continue
                self.pending.pop(job.key)
                self.active[job.key, job.generation] = job
                self.notify(job.meta.doc_id)
                task = asyncio.create_task(self._execute(job))
                self.tasks[job.key, job.generation] = task
                task.add_done_callback(partial(self._finished, job))
            deadlines = [
                *self.engine_config_errors.values(),
                *map(self._due, self.pending.values()),
            ]
            wait = min((d - now for d in deadlines if d > now), default=None)
            try:
                await asyncio.wait_for(self.wakeup.wait(), wait)
            except TimeoutError:
                continue

    def _still_current(self, job: Job) -> bool:
        return (
            not self.closed
            and job.meta.doc_id not in self.tombstones
            and self.generations.get(job.key, 0) == job.generation
        )

    async def _execute(self, job: Job) -> None:
        started = monotonic()
        remote = job.engine.info.remote
        pool = self.remote_pool if remote else self.local_pool
        if not remote and self.local_idle:
            self.local_idle.cancel()
            self.local_idle = None
        try:
            if not self._still_current(job):
                return
            build = start_indexes(job.directory, job.meta)
            raw = None
            raw_file = (
                job.directory
                / "engines"
                / job.engine.info.namespace
                / "raw"
                / f"p{job.page:04}.json"
            )
            if job.engine.async_parse and (job.force or not raw_file.is_file()):
                raw = await job.engine.async_parse(
                    job.directory / "source.pdf", job.page
                )
            if raw is not None and raw.error_kind in NONTERMINAL_ERRORS:
                result = Outcome(raw)
            else:
                index, links = await build.wait_async()
                if not job.owners and job.pinned is None and raw is None:
                    return
                result = await asyncio.get_running_loop().run_in_executor(
                    pool, self._work, job, index, links, raw
                )
            if not self._still_current(job):
                return
            if result.raw:
                self._record_response(job.engine.info, result.raw, started)
            if result.raw and result.raw.error_kind == "config":
                ns = job.engine.info.namespace
                self.engine_config_errors[ns] = monotonic() + 30
                self.status[job.key] = "engine_config_error"
                for doc_id in self.watchers:
                    self.notify(doc_id)
            elif result.raw and result.raw.error_kind in {"transient", "rate_limited"}:
                self._backoff(job, result.raw)
            elif result.state:
                self.status[job.key] = result.state
            elif (
                result.committed
                and job.engine.info.namespace in self.engine_config_errors
            ):
                self.clear_engine_config_error(job.engine.info.namespace)
        except ScanCancelled:
            pass
        except EngineUnavailable:
            if self._still_current(job):
                self.status[job.key] = "engine_unavailable"
        except Exception:
            log.exception("Page job failed for %s page %d", job.meta.doc_id, job.page)
            if self._still_current(job) and (job.owners or job.pinned is not None):
                self.status[job.key] = "transient_failed"

    def _finished(self, job: Job, _task: asyncio.Task[None]) -> None:
        self.active.pop((job.key, job.generation), None)
        self.tasks.pop((job.key, job.generation), None)
        self._release_staged_page(job)
        if not job.engine.info.remote and not self.closed:
            self.local_idle = asyncio.get_running_loop().call_later(
                30, self.local_pool.submit, self._close_local
            )
        self.notify(job.meta.doc_id)
        self.wakeup.set()

    def _release_staged_page(self, job: Job) -> None:
        # Automatic backoff keeps the same staged job; terminal outcomes restore
        # the cached page unless a newer force operation now owns the slot.
        with self.guard:
            if (
                job.force
                and self.generations.get(job.key, 0) == job.generation
                and self.pending.get(job.key) is not job
            ):
                self.blocked.discard(job.key)

    def _close_local(self) -> None:
        if self.local_plugin:
            self.local_plugin[1].close()
            self.local_plugin = None

    def _recognize(self, job: Job) -> PageResult | None:
        factory = job.engine.factory
        if factory is None:
            return None
        source = job.directory / "source.pdf"
        ns = job.engine.info.namespace
        if not job.engine.info.remote:
            if not self.local_plugin or self.local_plugin[0] != ns:
                self._close_local()
                plugin = factory()
                plugin.load()
                self.local_plugin = ns, plugin
            return self.local_plugin[1].parse_page(source, job.page)
        plugin = factory()
        try:
            plugin.load()
            return plugin.parse_page(source, job.page)
        finally:
            plugin.close()

    def _work(
        self, job: Job, index: TextLayerIndex, links: LinkIndex, raw: PageResult | None
    ) -> Outcome:
        directory = job.directory
        engine_dir = directory / "engines" / job.engine.info.namespace
        name = f"p{job.page:04}.json"
        raw_path = engine_dir / "raw" / name
        if not self._still_current(job):
            return Outcome()
        if not job.force:
            cached = load_ready_slice(engine_dir, job.page)
            if cached is not None and cached.normalizer_version == norm.VERSION:
                return Outcome()
        if index.states[job.page - 1] == "none" and not job.engine.info.supports_ocr:
            return Outcome(state="unsupported_scan")
        previous = raw_path.is_file()
        if raw is None:
            raw = (
                PageResult.model_validate_json(raw_path.read_bytes())
                if previous and not job.force
                else self._recognize(job)
            )
        if raw is None:
            return Outcome(state="engine_disabled")
        if raw.page_num != job.page:
            raise ValueError("Engine returned a different page")
        if raw.error_kind in NONTERMINAL_ERRORS:
            return Outcome(raw)
        if job.force and previous and raw.status == "failed":
            return Outcome(raw, state="fatal_failed")
        result = norm.normalize(
            raw,
            job.engine.info,
            job.meta,
            index,
            directory / "source.pdf",
            lambda key, _: key + ".webp",
            links,
        )
        committed = self._commit(
            job, engine_dir, index, raw, result, name, not previous or job.force
        )
        return Outcome(raw if not previous or job.force else None, committed=committed)

    def _commit(
        self,
        job: Job,
        engine_dir: Path,
        index: TextLayerIndex,
        raw: PageResult,
        result: Slice,
        name: str,
        write_raw: bool,
    ) -> bool:
        jobs_root = self.root / ".jobs"
        jobs_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=jobs_root) as temp:
            stage = Path(temp)
            if write_raw:
                write_model(stage / "raw.json", raw)
            write_model(stage / "slice.json", result)
            with self.document_lock(job.meta.doc_id):
                # Serialize destination I/O with deletion and asset publication.
                if not self._still_current(job):
                    return False
                (engine_dir / "raw").mkdir(parents=True, exist_ok=True)
                (engine_dir / "slices").mkdir(parents=True, exist_ok=True)
                info_path = engine_dir / "info.json"
                if not info_path.is_file():
                    write_model(stage / "info.json", job.engine.info)
                with FileLock(engine_dir / f".p{job.page:04}.lock"):
                    with self.guard:
                        if not self._still_current(job):
                            return False
                        if (stage / "info.json").is_file():
                            os.replace(stage / "info.json", info_path)
                        if write_raw:
                            os.replace(stage / "raw.json", engine_dir / "raw" / name)
                        os.replace(stage / "slice.json", engine_dir / "slices" / name)
                        self.blocked.discard(job.key)
                for crop in (engine_dir / "crops").glob(f"p{job.page:04}-*.webp"):
                    crop.unlink(missing_ok=True)
                if job.engine.info.supports_ocr and result.status == "ok":
                    from readweb.adapters.pdf.textlayer import record_ocr_language

                    record_ocr_language(job.directory, job.meta, index, result)
                return True

    async def delete(self, directory: Path, doc_id: str) -> None:
        with self.guard:
            self.tombstones.add(doc_id)
            for key in [key for key in self.pending if key[0] == doc_id]:
                del self.pending[key]
            for job in self.active.values():
                if job.meta.doc_id == doc_id:
                    self.generations[job.key] = max(
                        self.generations.get(job.key, 0), job.generation + 1
                    )
                    if job.engine.async_parse and (
                        task := self.tasks.get((job.key, job.generation))
                    ):
                        task.cancel()
            self.blocked.difference_update(
                {key for key in self.blocked if key[0] == doc_id}
            )
            for key in [key for key in self.status if key[0] == doc_id]:
                del self.status[key]
        self.notify(doc_id)
        self.wakeup.set()
        # A worker can have joined indexing before an upload registered a watcher.
        if build := current_index_build(directory):
            build.cancelled.set()
            try:
                await build.wait_async()
            except ScanCancelled:
                pass
            except Exception:
                log.warning("Removing %s after index failure", doc_id)
        trashed = self.root / f".trash-{doc_id}-{uuid4().hex}"

        def move_to_trash() -> None:
            with self.document_lock(doc_id):
                if directory.exists():
                    directory.rename(trashed)

        await asyncio.to_thread(move_to_trash)
        task = asyncio.create_task(asyncio.to_thread(shutil.rmtree, trashed, True))
        self.trash.add(task)
        task.add_done_callback(self.trash.discard)

    def request_shutdown(self) -> None:
        with self.guard:
            self.closed = True
            abandoned = list(self.pending.values())
            self.pending.clear()
            for job in abandoned:
                self._release_staged_page(job)
        self.wakeup.set()
        for doc_id in list(self.watchers):
            self.notify(doc_id)

    def clear_engine_config_error(self, namespace: str) -> None:
        self.engine_config_errors.pop(namespace, None)
        for key, state in list(self.status.items()):
            if key[1] == namespace and state == "engine_config_error":
                del self.status[key]
        for doc_id in self.watchers:
            self.notify(doc_id)
        self.wakeup.set()

    def set_remote_capacity(self, namespace: str, capacity: int) -> None:
        self.remote_capacity[namespace] = capacity
        self.wakeup.set()

    def revoke_remote_jobs(self, namespace: str) -> int:
        discarded: set[PageKey] = set()
        self.clear_engine_config_error(namespace)
        self.cooldown.pop(namespace, None)
        self.recovery.pop(namespace, None)
        with self.guard:
            for job in [*self.pending.values(), *self.active.values()]:
                if job.engine.info.remote and job.engine.info.namespace == namespace:
                    self.generations[job.key] = max(
                        self.generations.get(job.key, 0), job.generation + 1
                    )
                    self.blocked.discard(job.key)
                    self.pending.pop(job.key, None)
                    if job.pinned is not None:
                        discarded.add(job.key)
                        self.status[job.key] = "engine_settings_changed"
                    if job.engine.async_parse and (
                        task := self.tasks.get((job.key, job.generation))
                    ):
                        task.cancel()
                    self.notify(job.meta.doc_id)
        self.wakeup.set()
        return len(discarded)

    async def shutdown(self) -> None:
        self.request_shutdown()
        for timer in self.expiry.values():
            timer.cancel()
        if self.local_idle:
            self.local_idle.cancel()
        if self.runner:
            await self.runner
        tasks = [*self.tasks.values(), *self.builds.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.remote_pool.shutdown(wait=False, cancel_futures=True)
        self.local_pool.shutdown(wait=False, cancel_futures=True)
        if self.local_plugin:
            await asyncio.to_thread(self._close_local)
