"""Per-account rate limiting (PROMPT §7 / ARCHITECTURE §10; identity = the token's sub).

Fixed window, in memory. This is correct ONLY because uvicorn runs ONE worker —
stated here and in the README. Behind a Protocol so Redis can replace it when
scaling out. Every attempt counts (including requests that later fail).
"""

from __future__ import annotations

import math
import threading
import time
from typing import Protocol

from app.core.exceptions import AppError


class RateLimiter(Protocol):
    def check(self, identity: str) -> None:
        """Count one attempt; raise RATE_LIMIT_EXCEEDED (429 + Retry-After) when over."""
        ...


class InMemoryRateLimiter:
    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self._max = max_requests
        self._window = window_seconds
        self._lock = threading.Lock()
        self._windows: dict[str, tuple[float, int]] = {}

    def check(self, identity: str) -> None:
        now = time.monotonic()
        with self._lock:
            start, count = self._windows.get(identity, (now, 0))
            if now - start >= self._window:
                start, count = now, 0
            count += 1
            self._windows[identity] = (start, count)
            if count > self._max:
                retry_after = max(1, math.ceil(self._window - (now - start)))
                raise AppError(
                    "RATE_LIMIT_EXCEEDED",
                    "Rate limit exceeded for this account.",
                    details={"limit": self._max, "window_seconds": int(self._window)},
                    headers={"Retry-After": str(retry_after)},
                )
