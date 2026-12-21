"""Thread-safe per-API-key sliding-window rate limiter."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable

from app.tms.idempotency import hash_api_key


class PerKeyRateLimiter:
    """Enforce a maximum request rate independently for each TMS API key.

    Keys are stored strictly as SHA-256 hashes so raw tokens are never retained
    in rate-limiter state.
    """

    def __init__(
        self,
        max_requests: int = 28,
        window_seconds: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._history: dict[str, deque[float]] = {}
        self._blocked_until: dict[str, float] = {}

    def acquire(self, api_key: str) -> float:
        """Wait until one request slot is available for ``api_key``.

        Returns:
            Total seconds slept before the slot was granted.
        """
        bucket = hash_api_key(api_key)
        slept = 0.0
        while True:
            wait_seconds = 0.0
            with self._lock:
                now = self._clock()
                blocked_until = self._blocked_until.get(bucket, 0.0)
                if blocked_until > now:
                    wait_seconds = blocked_until - now
                else:
                    timestamps = self._history.setdefault(bucket, deque())
                    cutoff = now - self.window_seconds
                    while timestamps and timestamps[0] <= cutoff:
                        timestamps.popleft()
                    if len(timestamps) < self.max_requests:
                        timestamps.append(now)
                        return slept
                    wait_seconds = max(0.0, self.window_seconds - (now - timestamps[0]))
            if wait_seconds > 0:
                self._sleeper(wait_seconds)
                slept += wait_seconds

    def penalize(self, api_key: str, retry_after_seconds: float) -> None:
        """Block requests for ``api_key`` until ``Retry-After`` elapses."""
        if retry_after_seconds <= 0:
            return
        bucket = hash_api_key(api_key)
        with self._lock:
            target = self._clock() + retry_after_seconds
            current = self._blocked_until.get(bucket, 0.0)
            if target > current:
                self._blocked_until[bucket] = target
