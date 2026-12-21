"""Unit tests for per-key rate limiting and Retry-After parsing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

from app.tms.client import parse_retry_after
from app.tms.rate_limiter import PerKeyRateLimiter


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_rate_limiter_enforces_window_and_isolates_keys() -> None:
    clock = FakeClock()
    limiter = PerKeyRateLimiter(
        max_requests=3,
        window_seconds=60.0,
        clock=clock.time,
        sleeper=clock.sleep,
    )

    for _ in range(3):
        assert limiter.acquire("tenant-key-alpha") == 0.0

    # Different key is completely unaffected
    assert limiter.acquire("tenant-key-beta") == 0.0

    # 4th call on first key waits full remaining window
    slept = limiter.acquire("tenant-key-alpha")
    assert slept == 60.0
    assert clock.sleeps == [60.0]

    # Raw keys must never be stored in limiter state
    assert "tenant-key-alpha" not in limiter._history
    assert "tenant-key-beta" not in limiter._history


def test_rate_limiter_honors_penalty() -> None:
    clock = FakeClock()
    limiter = PerKeyRateLimiter(
        max_requests=30,
        window_seconds=60.0,
        clock=clock.time,
        sleeper=clock.sleep,
    )
    limiter.penalize("tenant-key-alpha", 12.0)
    assert limiter.acquire("tenant-key-alpha") == 12.0
    assert limiter.acquire("tenant-key-beta") == 0.0


def test_parse_retry_after_seconds_and_http_date() -> None:
    assert parse_retry_after("7") == 7.0
    assert parse_retry_after("1.5") == 1.5
    assert parse_retry_after("-3") == 0.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("not-a-date") is None

    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
    header = format_datetime(now + timedelta(seconds=15), usegmt=True)
    parsed = parse_retry_after(header, now_epoch=now.timestamp())
    assert parsed is not None
    assert abs(parsed - 15.0) < 0.01
