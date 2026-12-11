"""OcrWorkerPool supervisor (ARCHITECTURE §6.2, PROMPT §3.4).

Processes (spawn), one exclusive lease per request, pages sent one at a time over a
duplex pipe. A receiver thread per worker blocks on recv() and resolves
concurrent.futures.Future objects (thread-safe; the event loop is never involved —
ConversionService runs off-loop). A watchdog thread SIGKILLs workers whose lease
deadline passed; pipe EOF unblocks the receiver -> OCR_TIMEOUT -> respawn.

Readiness: loading / ok / degraded (a worker is respawning) / unhealthy (crash loop:
>= 3 crashes in 60 s, or no worker ever became ready). Only real crashes count: a
deadline kill is the supervisor doing its job, and a recycle is a planned restart.
Respawns back off exponentially while crashes accumulate (0 s, 1 s, 2 s ... 60 s), so a
broken model dir does not spin. A pool that failed its initial load recovers on its own
once a worker reports ready. Admission: FIFO lease waiters, bounded by OCR_QUEUE_MAX
and OCR_QUEUE_WAIT_SECONDS -> SERVER_BUSY.

Implementation note: ARCHITECTURE §6.2 describes asyncio futures; this implementation
uses threading + concurrent.futures because conversion is synchronous (PROMPT §2)
and runs in worker threads — same guarantees, no loop bridging needed.
"""

from __future__ import annotations

import contextlib
import logging
import math
import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from typing import TYPE_CHECKING, Any

from app.core.exceptions import AppError
from app.engines.base import OcrPageOptions, OcrPageResult
from app.engines.fake import FakeSpec, fake_worker_main

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.engines.paddle.models import PaddleInitConfig

logger = logging.getLogger(__name__)

_CRASH_LOOP_WINDOW = 60.0
_CRASH_LOOP_EXITS = 3
_WATCHDOG_INTERVAL = 0.2
_MAX_BACKOFF = 60.0


@dataclass(frozen=True)
class PoolConfig:
    workers: int = 1
    queue_max: int = 8
    queue_wait_seconds: float = 60.0
    job_timeout_seconds: float = 300.0  # per lease = whole OCR part of one request
    startup_timeout_seconds: float = 120.0
    est_seconds_per_page: float = 30.0
    kind: str = "paddle"  # "paddle" | "fake"
    fake_spec: FakeSpec | None = None
    paddle_init: PaddleInitConfig | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> PoolConfig:
        from app.engines.paddle.models import init_from_settings

        return cls(
            workers=settings.ocr_workers,
            queue_max=settings.ocr_queue_max,
            queue_wait_seconds=float(settings.ocr_queue_wait_seconds),
            job_timeout_seconds=float(settings.convert_timeout_seconds),
            startup_timeout_seconds=float(settings.ocr_startup_timeout_seconds),
            est_seconds_per_page=settings.ocr_est_seconds_per_page,
            kind="fake" if settings.ocr_engine == "fake" else "paddle",
            paddle_init=init_from_settings(settings),
        )


@dataclass
class _Job:
    job_id: str
    future: Future[OcrPageResult]
    timed_out: bool = False


@dataclass
class _Lease:
    pool: OcrWorkerPool
    handle: _Handle
    pages_hint: int
    deadline: float
    invalid: bool = False
    released: bool = False

    def run_page(self, png: bytes, options: OcrPageOptions) -> OcrPageResult:
        if self.invalid or self.released:
            raise AppError("CONVERSION_FAILED", "OCR lease is no longer valid.")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise AppError("OCR_TIMEOUT", "OCR budget exhausted.")
        job = _Job(job_id=uuid.uuid4().hex, future=Future())
        with self.handle.lock:
            self.handle.current_job = job
        try:
            try:
                self.handle.conn.send(("job", job.job_id, png, options))
            except (OSError, BrokenPipeError) as exc:
                raise AppError("CONVERSION_FAILED", "OCR worker is unavailable.") from exc
            return job.future.result(timeout=remaining + 2.0)
        except FutureTimeoutError as exc:
            raise AppError("OCR_TIMEOUT", "OCR page timed out.") from exc
        finally:
            with self.handle.lock:
                self.handle.current_job = None

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        self.pool._release_lease(self)


@dataclass
class _Handle:
    proc: BaseProcess
    conn: Connection
    receiver: threading.Thread
    lock: threading.Lock = field(default_factory=threading.Lock)
    ready: threading.Event = field(default_factory=threading.Event)
    current_job: _Job | None = None
    busy_lease: _Lease | None = None
    dead: bool = False
    killed: bool = False  # SIGKILLed by the watchdog at a lease deadline
    recycle: bool = False  # worker asked for a restart (memory after pipeline eviction)
    stopping: bool = False  # supervisor sent `shutdown` (recycle): exit is planned
    startup_error: str | None = None


@dataclass
class _Waiter:
    event: threading.Event
    pages_hint: int
    lease: _Lease | None = None
    expired: bool = False


class OcrWorkerPool:
    def __init__(self, config: PoolConfig) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._handles: list[_Handle] = []
        self._free: deque[_Handle] = deque()
        self._waiters: deque[_Waiter] = deque()
        self._crashes: deque[float] = deque()
        self._initial_ready = False
        self._startup_failed = False
        self._closed = False
        self._watchdog: threading.Thread | None = None
        self._stop = threading.Event()

    # ---- lifecycle ----
    def start(self) -> None:
        """Spawn workers and wait (bounded) for the initial model load. Blocking: the app
        lifespan runs it in a thread so /readyz can answer "loading" meanwhile."""
        with self._lock:
            if self._closed:
                return
            for _ in range(self.config.workers):
                self._handles.append(self._spawn_handle())
        self._watchdog = threading.Thread(target=self._watchdog_loop, daemon=True)
        self._watchdog.start()
        deadline = time.monotonic() + self.config.startup_timeout_seconds
        while time.monotonic() < deadline and not self._stop.is_set():
            with self._lock:
                if self._startup_failed:
                    break
                if all(h.ready.is_set() and not h.startup_error for h in self._handles):
                    self._mark_ready_locked()
                    break
            time.sleep(0.05)
        with self._lock:
            if not self._initial_ready and not self._closed:
                self._startup_failed = True
                logger.error("ocr_pool_startup_failed")

    def _mark_ready_locked(self) -> None:
        self._initial_ready = True
        self._startup_failed = False
        for handle in self._handles:
            if self._usable(handle) and handle not in self._free:
                self._free.append(handle)
        self._grant_waiters_locked()

    def _usable(self, handle: _Handle) -> bool:
        return (
            handle.ready.is_set()
            and not handle.startup_error
            and not handle.dead
            and not handle.stopping
            and handle.busy_lease is None
        )

    def _spawn_handle(self) -> _Handle:
        ctx = get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=True)
        if self.config.kind == "fake":
            target: Any = fake_worker_main
            args: tuple[Any, ...] = (child_conn, self.config.fake_spec or FakeSpec())
        else:
            from app.engines.paddle.worker import paddle_worker_main

            target = paddle_worker_main
            args = (child_conn, self.config.paddle_init)
        proc = ctx.Process(target=target, args=args, daemon=True)
        proc.start()
        child_conn.close()
        handle = _Handle(proc=proc, conn=parent_conn, receiver=threading.Thread())
        handle.receiver = threading.Thread(target=self._receiver_loop, args=(handle,), daemon=True)
        handle.receiver.start()
        return handle

    def close(self) -> None:
        with self._lock:
            self._closed = True
            handles = list(self._handles)
            waiters = list(self._waiters)
            self._waiters.clear()
        self._stop.set()
        for waiter in waiters:
            waiter.expired = True
            waiter.event.set()
        for handle in handles:
            with contextlib.suppress(OSError, BrokenPipeError):
                handle.conn.send(("shutdown",))
        for handle in handles:
            handle.proc.join(timeout=5.0)
            if handle.proc.is_alive():
                handle.proc.terminate()
                handle.proc.join(timeout=2.0)
            if handle.proc.is_alive():
                handle.proc.kill()
        if self._watchdog is not None:
            self._watchdog.join(timeout=2.0)

    # ---- state / admission ----
    def _recent_crashes_locked(self) -> int:
        now = time.monotonic()
        while self._crashes and now - self._crashes[0] >= _CRASH_LOOP_WINDOW:
            self._crashes.popleft()
        return len(self._crashes)

    def state(self) -> str:
        with self._lock:
            if self._closed or self._startup_failed:
                return "unhealthy"
            if self._recent_crashes_locked() >= _CRASH_LOOP_EXITS:
                return "unhealthy"
            if not self._initial_ready:
                return "loading"
            if any(h.dead or h.stopping or not h.ready.is_set() for h in self._handles):
                return "degraded"
            return "ok"

    def _retry_after(self) -> str:
        pending = sum(h.busy_lease.pages_hint for h in self._handles if h.busy_lease)
        pending += sum(w.pages_hint for w in self._waiters)
        seconds = math.ceil(
            pending / max(1, self.config.workers) * self.config.est_seconds_per_page
        )
        return str(max(1, min(120, seconds)))

    def _busy_error(self) -> AppError:
        return AppError(
            "SERVER_BUSY", "OCR queue is full.", headers={"Retry-After": self._retry_after()}
        )

    def acquire_lease(self, ocr_pages: int) -> _Lease:
        with self._lock:
            if self.state() == "unhealthy":
                # not a full queue: models missing/stale or a crash loop
                raise AppError(
                    "SERVER_BUSY",
                    "OCR is temporarily unavailable.",
                    headers={"Retry-After": "30"},
                )
            if self._free:
                handle = self._free.popleft()
                return self._grant(handle, ocr_pages)
            if len(self._waiters) >= self.config.queue_max:
                raise self._busy_error()
            waiter = _Waiter(event=threading.Event(), pages_hint=ocr_pages)
            self._waiters.append(waiter)
        waiter.event.wait(timeout=self.config.queue_wait_seconds)
        with self._lock:
            # a grant can land between the wait timing out and this lock: take it rather
            # than leak a leased worker nobody holds
            if waiter.lease is not None:
                return waiter.lease
            waiter.expired = True
            if waiter in self._waiters:
                self._waiters.remove(waiter)
            raise self._busy_error()

    def _grant(self, handle: _Handle, pages_hint: int) -> _Lease:
        lease = _Lease(
            pool=self,
            handle=handle,
            pages_hint=pages_hint,
            deadline=time.monotonic() + self.config.job_timeout_seconds,
        )
        handle.busy_lease = lease
        return lease

    def _release_lease(self, lease: _Lease) -> None:
        with self._lock:
            handle = lease.handle
            if handle.busy_lease is lease:
                handle.busy_lease = None
            if handle.dead or self._closed:
                return
            if handle.recycle and not handle.stopping:
                handle.stopping = True
                logger.info("ocr_worker_recycle")
                with contextlib.suppress(OSError, BrokenPipeError):
                    handle.conn.send(("shutdown",))
                return
            if self._usable(handle) and handle not in self._free:
                self._free.append(handle)
                self._grant_waiters_locked()

    def _grant_waiters_locked(self) -> None:
        while self._free and self._waiters:
            waiter = self._waiters.popleft()
            if waiter.expired:
                continue
            handle = self._free.popleft()
            waiter.lease = self._grant(handle, waiter.pages_hint)
            waiter.event.set()

    # ---- worker IO ----
    def _receiver_loop(self, handle: _Handle) -> None:
        while True:
            try:
                msg = handle.conn.recv()
            except (EOFError, OSError):
                break
            kind = msg[0]
            if kind == "ready":
                handle.ready.set()
                with self._lock:
                    if self._initial_ready:
                        if self._usable(handle) and handle not in self._free:
                            self._free.append(handle)
                        self._grant_waiters_locked()
                    elif self._startup_failed and not self._closed:
                        logger.info("ocr_pool_recovered")
                        # the failed start-up attempts (e.g. models installed late) are not a
                        # crash loop of a working pool: do not keep /readyz red for 60 s
                        self._crashes.clear()
                        self._mark_ready_locked()
            elif kind == "startup_error":
                handle.startup_error = str(msg[1])
                handle.ready.set()
                with self._lock:
                    if not self._initial_ready:
                        self._startup_failed = True
                logger.error("ocr_worker_startup_error", extra={"reason": handle.startup_error})
            elif kind == "recycle":
                handle.recycle = True
            elif kind in ("result", "error"):
                with handle.lock:
                    job = handle.current_job
                if job is not None and job.job_id == msg[1] and not job.future.done():
                    if kind == "result":
                        job.future.set_result(msg[2])
                    else:
                        job.future.set_exception(AppError(str(msg[2]), str(msg[3])))
        self._worker_died(handle)

    def _worker_died(self, handle: _Handle) -> None:
        with self._lock:
            if handle.dead:
                return
            handle.dead = True
            planned = handle.stopping or handle.killed
            if not planned:
                self._crashes.append(time.monotonic())
            if handle in self._free:
                self._free.remove(handle)
            job = handle.current_job
            lease = handle.busy_lease
            handle.busy_lease = None
            if job is not None and not job.future.done():
                if job.timed_out:
                    job.future.set_exception(
                        AppError("OCR_TIMEOUT", "OCR worker killed at deadline.")
                    )
                else:
                    job.future.set_exception(AppError("CONVERSION_FAILED", "OCR worker crashed."))
            if lease is not None:
                lease.invalid = True
            closed = self._closed
            crashes = self._recent_crashes_locked()
        if not closed:
            delay = 0.0 if planned or crashes <= 1 else min(_MAX_BACKOFF, 2.0 ** (crashes - 2))
            threading.Thread(target=self._respawn, args=(handle, delay), daemon=True).start()

    def _respawn(self, old: _Handle, delay: float) -> None:
        try:
            old.proc.join(timeout=2.0)
            if old.proc.is_alive():
                old.proc.kill()
            old.conn.close()
        except OSError:
            pass
        if delay and self._stop.wait(delay):
            return  # closed while backing off
        if self._closed:
            return
        new = self._spawn_handle()  # process start outside the pool lock
        with self._lock:
            if not self._closed:
                self._handles = [new if h is old else h for h in self._handles]
                logger.info("ocr_worker_respawned", extra={"backoff_seconds": delay})
                return
        with contextlib.suppress(OSError, BrokenPipeError):
            new.conn.send(("shutdown",))
        new.proc.join(timeout=2.0)
        if new.proc.is_alive():
            new.proc.kill()

    def _watchdog_loop(self) -> None:
        while not self._stop.wait(_WATCHDOG_INTERVAL):
            now = time.monotonic()
            with self._lock:
                for handle in self._handles:
                    lease = handle.busy_lease
                    if lease is None or lease.deadline >= now or handle.killed:
                        continue
                    with handle.lock:
                        job = handle.current_job
                        if job is not None:
                            job.timed_out = True
                    handle.killed = True
                    logger.warning("ocr_lease_deadline_kill")
                    with contextlib.suppress(OSError, ValueError):
                        handle.proc.kill()
