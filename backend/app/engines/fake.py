"""Fake OCR engine for the default test run (no paddle, no models, no network).

Two forms:
- FakeOcrEngine: in-process engine implementing the lease protocol (service tests).
- fake_worker_main + FakeSpec: runs inside pool worker processes so the supervisor's
  timeout/kill/respawn/busy/crash paths are exercised for real (pool tests).
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass

from app.core.exceptions import AppError
from app.documents import ir
from app.engines.base import OcrPageOptions, OcrPageResult


@dataclass(frozen=True)
class FakeSpec:
    startup_delay: float = 0.0
    job_delay: float = 0.0
    delay_job: int | None = None  # delay only this job number (needs shared_counter)
    crash_on_job: int | None = None  # 1-based job counter -> os._exit(1)
    error_on_job: int | None = None
    result_text: str = "Texte OCR simulé."
    confidence: float = 0.99  # mean confidence reported for every page
    startup_error: str | None = None  # report a start-up failure instead of ready
    fail_startups: int | None = None  # with shared_counter: only the first N starts fail
    recycle_on_job: int | None = None  # ask the supervisor for a recycle on this job
    shared_counter: object = None  # multiprocessing.Value: counter survives respawns


def fake_result(options: OcrPageOptions, text: str, confidence: float = 0.99) -> OcrPageResult:
    meta = ir.BlockMeta(source="ocr", page_number=options.page_number, confidence=confidence)
    return OcrPageResult(
        blocks=[ir.Paragraph(meta=meta, inlines=[ir.Text(text=text)])],
        assets=[],
        mean_confidence=confidence,
        warnings=[],
    )


def fake_worker_main(conn: object, spec: FakeSpec) -> None:
    """Worker-process entry for pool tests (spawn-picklable by reference)."""
    if spec.startup_delay:
        time.sleep(spec.startup_delay)
    if spec.startup_error is not None:
        failing = True
        if spec.fail_startups is not None and spec.shared_counter is not None:
            counter_obj = spec.shared_counter
            with counter_obj.get_lock():  # type: ignore[attr-defined]
                counter_obj.value += 1  # type: ignore[attr-defined]
                failing = counter_obj.value <= spec.fail_startups  # type: ignore[attr-defined]
        if failing:
            conn.send(("startup_error", spec.startup_error))  # type: ignore[attr-defined]
            return
    conn.send(("ready",))  # type: ignore[attr-defined]
    counter = 0
    while True:
        try:
            msg = conn.recv()  # type: ignore[attr-defined]
        except EOFError:
            return
        if msg[0] == "shutdown":
            return
        if msg[0] != "job":
            continue
        _, job_id, _png, options = msg
        if spec.shared_counter is not None:
            counter_obj = spec.shared_counter
            with counter_obj.get_lock():  # type: ignore[attr-defined]
                counter_obj.value += 1  # type: ignore[attr-defined]
                counter = counter_obj.value  # type: ignore[attr-defined]
        else:
            counter += 1
        if spec.crash_on_job == counter:
            os._exit(1)
        if spec.recycle_on_job == counter:
            conn.send(("recycle",))  # type: ignore[attr-defined]
        delay = spec.job_delay
        if spec.delay_job is not None:
            delay = spec.job_delay if counter == spec.delay_job else 0.0
        if delay:
            time.sleep(delay)
        if spec.error_on_job == counter:
            conn.send(("error", job_id, "CONVERSION_FAILED", "fake engine error"))  # type: ignore[attr-defined]
            continue
        conn.send(("result", job_id, fake_result(options, spec.result_text, spec.confidence)))  # type: ignore[attr-defined]


class _FakeLease:
    def __init__(self, engine: FakeOcrEngine, pages: int) -> None:
        self._engine = engine
        self._pages = pages
        self._released = False

    def run_page(self, png: bytes, options: OcrPageOptions) -> OcrPageResult:
        if self._released:
            raise AppError("CONVERSION_FAILED", "Lease already released.")
        return self._engine.run_page_sync(png, options)

    def release(self) -> None:
        self._released = True
        self._engine._release(self._pages)


class FakeOcrEngine:
    """In-process fake with the same lease semantics (serialized, bounded queue)."""

    def __init__(
        self,
        spec: FakeSpec | None = None,
        queue_max: int = 8,
        queue_wait_seconds: float = 5.0,
    ) -> None:
        self.spec = spec if spec is not None else FakeSpec()
        self._lock = threading.Lock()
        self._busy = False
        self._queue_max = queue_max
        self._queue_wait = queue_wait_seconds
        self._waiting = 0
        self._counter = 0
        self._closed = False

    def state(self) -> str:
        return "ok" if not self._closed else "unhealthy"

    def run_page_sync(self, png: bytes, options: OcrPageOptions) -> OcrPageResult:
        self._counter += 1
        if self.spec.crash_on_job == self._counter:
            raise AppError("CONVERSION_FAILED", "Fake worker crashed.")
        if self.spec.job_delay:
            time.sleep(self.spec.job_delay)
        if self.spec.error_on_job == self._counter:
            raise AppError("CONVERSION_FAILED", "fake engine error")
        return fake_result(options, self.spec.result_text, self.spec.confidence)

    def acquire_lease(self, ocr_pages: int) -> _FakeLease:
        deadline = time.monotonic() + self._queue_wait
        with self._lock:
            if self._closed:
                raise AppError("SERVER_BUSY", "Engine closed.", headers={"Retry-After": "1"})
        while True:
            with self._lock:
                if not self._busy:
                    self._busy = True
                    return _FakeLease(self, ocr_pages)
                if self._waiting >= self._queue_max:
                    raise AppError("SERVER_BUSY", "OCR queue full.", headers={"Retry-After": "1"})
                self._waiting += 1
            time.sleep(0.01)
            with self._lock:
                self._waiting -= 1
            if time.monotonic() > deadline:
                raise AppError(
                    "SERVER_BUSY", "OCR queue wait timed out.", headers={"Retry-After": "1"}
                )

    def _release(self, pages: int) -> None:
        with self._lock:
            self._busy = False

    def close(self) -> None:
        self._closed = True
