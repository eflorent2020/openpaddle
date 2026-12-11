"""Pool supervisor tests with REAL processes + fake worker (no paddle).

Covers the Phase 5 gate: timeout kill + respawn, busy admission, crash recovery,
readiness states, crash-loop, lease exclusivity, shutdown.
"""

from __future__ import annotations

import threading
import time

import pytest

from app.core.exceptions import AppError
from app.engines.base import OcrPageOptions
from app.engines.fake import FakeSpec
from app.engines.pool import OcrWorkerPool, PoolConfig

PNG = b"\x89PNG fake bytes"  # fake worker ignores content


def make_pool(spec: FakeSpec, **overrides: object) -> OcrWorkerPool:
    kwargs: dict[str, object] = {
        "workers": 1,
        "queue_max": 4,
        "queue_wait_seconds": 2.0,
        "job_timeout_seconds": 10.0,
        "startup_timeout_seconds": 10.0,
        "est_seconds_per_page": 1.0,
        "kind": "fake",
        "fake_spec": spec,
    }
    kwargs.update(overrides)
    pool = OcrWorkerPool(PoolConfig(**kwargs))  # type: ignore[arg-type]
    pool.start()
    return pool


def run_one(pool: OcrWorkerPool) -> str:
    lease = pool.acquire_lease(1)
    try:
        result = lease.run_page(PNG, OcrPageOptions(page_number=1))
        assert result.mean_confidence == 0.99
        return "".join(
            n.text for b in result.blocks for n in getattr(b, "inlines", []) if hasattr(n, "text")
        )
    finally:
        lease.release()


def test_ready_and_roundtrip() -> None:
    pool = make_pool(FakeSpec())
    try:
        assert pool.state() == "ok"
        assert "simulé" in run_one(pool)
    finally:
        pool.close()


def test_loading_state_before_ready() -> None:
    pool = OcrWorkerPool(
        PoolConfig(kind="fake", fake_spec=FakeSpec(startup_delay=0.6), startup_timeout_seconds=5.0)
    )
    started = threading.Thread(target=pool.start, daemon=True)
    started.start()
    time.sleep(0.15)
    assert pool.state() == "loading"
    started.join(timeout=5.0)
    assert pool.state() == "ok"
    pool.close()


def test_timeout_kills_and_respawns() -> None:
    import multiprocessing as mp

    counter = mp.get_context("spawn").Value("i", 0)
    pool = make_pool(
        FakeSpec(job_delay=5.0, delay_job=1, shared_counter=counter), job_timeout_seconds=0.5
    )
    try:
        with pytest.raises(AppError) as exc:
            run_one(pool)
        assert exc.value.code == "OCR_TIMEOUT"
        assert exc.value.status_code == 504
        # worker killed -> degraded, then respawned -> ok; next request works
        deadline = time.monotonic() + 5.0
        while pool.state() != "ok" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pool.state() == "ok"
        assert "simulé" in run_one(pool)
    finally:
        pool.close()


def test_queue_full_server_busy() -> None:
    pool = make_pool(FakeSpec(job_delay=0.6), queue_max=1)
    try:
        lease = pool.acquire_lease(1)  # leases the only worker
        busy: list[str] = []
        granted = threading.Event()

        def waiter() -> None:
            try:
                w = pool.acquire_lease(1)
                granted.set()
                w.release()
            except AppError as exc:
                busy.append(exc.code)

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        time.sleep(0.1)  # waiter queued
        with pytest.raises(AppError) as exc:
            pool.acquire_lease(1)  # queue full (1 waiter >= queue_max 1)
        assert exc.value.code == "SERVER_BUSY"
        assert exc.value.headers and "Retry-After" in exc.value.headers
        lease.release()
        t.join(timeout=5.0)
        assert granted.is_set() and not busy
    finally:
        pool.close()


def test_queue_wait_timeout() -> None:
    pool = make_pool(FakeSpec(job_delay=3.0), queue_wait_seconds=0.3)
    try:
        lease = pool.acquire_lease(1)
        with pytest.raises(AppError) as exc:
            pool.acquire_lease(1)
        assert exc.value.code == "SERVER_BUSY"
        lease.release()
    finally:
        pool.close()


def test_crash_recovery() -> None:
    import multiprocessing as mp

    counter = mp.get_context("spawn").Value("i", 0)
    pool = make_pool(FakeSpec(crash_on_job=1, shared_counter=counter))
    try:
        with pytest.raises(AppError) as exc:
            run_one(pool)
        assert exc.value.code == "CONVERSION_FAILED"
        deadline = time.monotonic() + 5.0
        while pool.state() != "ok" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pool.state() == "ok"
        assert "simulé" in run_one(pool)  # respawned worker serves the next request
    finally:
        pool.close()


def test_crash_loop_unhealthy() -> None:
    pool = make_pool(FakeSpec(crash_on_job=1))
    try:
        for _ in range(3):
            with pytest.raises(AppError):
                run_one(pool)
            time.sleep(0.1)
        assert pool.state() == "unhealthy"
        with pytest.raises(AppError) as exc:
            pool.acquire_lease(1)
        assert exc.value.code == "SERVER_BUSY"
    finally:
        pool.close()


def test_job_error_reported_worker_survives() -> None:
    pool = make_pool(FakeSpec(error_on_job=1))
    try:
        with pytest.raises(AppError) as exc:
            run_one(pool)
        assert exc.value.code == "CONVERSION_FAILED"
        assert pool.state() == "ok"
        assert "simulé" in run_one(pool)
    finally:
        pool.close()


def test_lease_exclusivity() -> None:
    pool = make_pool(FakeSpec(job_delay=0.3))
    try:
        order: list[str] = []

        def request(name: str) -> None:
            lease = pool.acquire_lease(1)
            try:
                order.append(f"{name}-start")
                lease.run_page(PNG, OcrPageOptions())
                order.append(f"{name}-end")
            finally:
                lease.release()

        threads = [threading.Thread(target=request, args=(n,)) for n in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)
        # one worker: requests never interleave
        assert order in (
            ["a-start", "a-end", "b-start", "b-end"],
            ["b-start", "b-end", "a-start", "a-end"],
        )
    finally:
        pool.close()


def test_shutdown() -> None:
    pool = make_pool(FakeSpec())
    pool.close()
    assert pool.state() == "unhealthy"
    with pytest.raises(AppError) as exc:
        pool.acquire_lease(1)
    assert exc.value.code == "SERVER_BUSY"


# ---- review regressions (Phase 5)


def wait_for(predicate, timeout: float = 5.0) -> bool:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_grant_racing_the_wait_timeout_is_not_leaked(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.engines.pool as pool_module

    pool = make_pool(FakeSpec())
    try:
        holder = pool.acquire_lease(1)

        class RacyEvent(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                holder.release()  # grants this waiter...
                return False  # ...but the wait reports a timeout

        monkeypatch.setattr(pool_module.threading, "Event", RacyEvent)
        lease = pool.acquire_lease(1)  # must take the grant, not raise SERVER_BUSY
        monkeypatch.undo()
        assert "simulé" in "".join(
            n.text for b in lease.run_page(PNG, OcrPageOptions()).blocks for n in b.inlines
        )
        lease.release()
        assert "simulé" in run_one(pool)  # the worker is back in rotation
    finally:
        pool.close()


def test_deadline_kills_do_not_make_the_pool_unhealthy() -> None:
    pool = make_pool(FakeSpec(job_delay=5.0), job_timeout_seconds=0.3, queue_wait_seconds=5.0)
    try:
        for _ in range(3):
            with pytest.raises(AppError) as exc:
                run_one(pool)
            assert exc.value.code == "OCR_TIMEOUT"
            assert wait_for(lambda: pool.state() == "ok")
        assert pool.state() == "ok"
    finally:
        pool.close()


def test_startup_error_backs_off_instead_of_spinning() -> None:
    pool = make_pool(FakeSpec(startup_error="models missing"), startup_timeout_seconds=2.0)
    try:
        assert pool.state() == "unhealthy"
        time.sleep(3.0)
        # immediate respawn after crash 1, then 1 s, 2 s...: a handful, not hundreds
        with pool._lock:
            crashes = len(pool._crashes)
        assert 2 <= crashes <= 5
    finally:
        pool.close()


def test_recovery_after_failed_startup_is_immediately_ok(tmp_path: object) -> None:
    import multiprocessing as mp

    # first 3 spawns report a start-up error (models missing), the 4th is healthy
    counter = mp.get_context("spawn").Value("i", 0)
    pool = make_pool(
        FakeSpec(startup_error="missing", fail_startups=3, shared_counter=counter),
        startup_timeout_seconds=1.0,
    )
    try:
        assert pool.state() == "unhealthy"
        assert wait_for(lambda: pool.state() == "ok", timeout=10.0)  # not after a 60 s window
        assert "simulé" in run_one(pool)
    finally:
        pool.close()


def test_slow_initial_load_recovers_after_startup_timeout() -> None:
    pool = make_pool(FakeSpec(startup_delay=1.0), startup_timeout_seconds=0.3)
    try:
        assert pool.state() == "unhealthy"
        assert wait_for(lambda: pool.state() == "ok")
        assert "simulé" in run_one(pool)
    finally:
        pool.close()


def test_worker_recycled_after_lease_when_it_asks() -> None:
    import multiprocessing as mp

    counter = mp.get_context("spawn").Value("i", 0)
    pool = make_pool(FakeSpec(recycle_on_job=1, shared_counter=counter))
    try:
        first_pid = pool._handles[0].proc.pid
        lease = pool.acquire_lease(2)
        lease.run_page(PNG, OcrPageOptions(page_number=1))
        lease.run_page(PNG, OcrPageOptions(page_number=2))  # same lease keeps working
        lease.release()
        assert wait_for(lambda: pool._handles[0].proc.pid != first_pid)
        assert wait_for(lambda: pool.state() == "ok")
        assert len(pool._crashes) == 0  # planned restart, not a crash
        assert "simulé" in run_one(pool)
    finally:
        pool.close()
