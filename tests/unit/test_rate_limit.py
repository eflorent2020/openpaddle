from __future__ import annotations

import time

import pytest

from app.core.exceptions import AppError
from app.services.rate_limit import InMemoryRateLimiter


def test_allows_up_to_limit_then_429() -> None:
    limiter = InMemoryRateLimiter(max_requests=3, window_seconds=60.0)
    for _ in range(3):
        limiter.check("key-a")
    with pytest.raises(AppError) as exc:
        limiter.check("key-a")
    assert exc.value.code == "RATE_LIMIT_EXCEEDED"
    assert exc.value.status_code == 429
    assert exc.value.headers and 1 <= int(exc.value.headers["Retry-After"]) <= 60


def test_window_resets() -> None:
    limiter = InMemoryRateLimiter(max_requests=1, window_seconds=0.15)
    limiter.check("key-a")
    with pytest.raises(AppError):
        limiter.check("key-a")
    time.sleep(0.2)
    limiter.check("key-a")  # new window


def test_keys_are_independent() -> None:
    limiter = InMemoryRateLimiter(max_requests=1, window_seconds=60.0)
    limiter.check("key-a")
    limiter.check("key-b")
    with pytest.raises(AppError):
        limiter.check("key-a")
    with pytest.raises(AppError):
        limiter.check("key-b")


def test_every_attempt_counts() -> None:
    limiter = InMemoryRateLimiter(max_requests=2, window_seconds=60.0)
    limiter.check("k")  # attempt that will fail downstream still counts
    limiter.check("k")
    with pytest.raises(AppError):
        limiter.check("k")
