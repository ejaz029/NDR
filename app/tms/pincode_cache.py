"""Thread-safe TTL cache for pincode serviceability responses."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from app.schemas.tms import TmsPincodeStatus


class PincodeCache:
    """In-memory TTL cache preventing redundant ``GET /v1/pincodes`` calls."""

    def __init__(
        self,
        ttl_seconds: float = 3600.0,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, TmsPincodeStatus]] = {}

    def get(self, pincode: str) -> TmsPincodeStatus | None:
        """Return cached status if present and unexpired, else ``None``."""
        if self.ttl_seconds <= 0:
            return None
        with self._lock:
            entry = self._entries.get(pincode)
            if entry is None:
                return None
            expires_at, value = entry
            if self._clock() >= expires_at:
                del self._entries[pincode]
                return None
            return value

    def set(self, status: TmsPincodeStatus) -> None:
        """Cache a pincode serviceability status."""
        if self.ttl_seconds <= 0:
            return
        with self._lock:
            self._entries[status.pincode] = (self._clock() + self.ttl_seconds, status)
