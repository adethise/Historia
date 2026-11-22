"""The two time domains: UTC wall clock for interchange, monotonic for ordering.

On Windows ``time.perf_counter_ns`` reads QueryPerformanceCounter, the same source
Node's ``process.hrtime`` uses, which keeps capture-sidecar timestamps comparable
(ADR 0004). ``time.monotonic_ns`` on Python 3.12/Windows has ~15 ms resolution, so
it is not used.
"""

import time
from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def mono_ns(self) -> int: ...

    def utc_now(self) -> datetime: ...


class SystemClock:
    def mono_ns(self) -> int:
        return time.perf_counter_ns()

    def utc_now(self) -> datetime:
        return datetime.now(UTC)


class FakeClock:
    """Deterministic clock for tests; advance it explicitly."""

    def __init__(self, start_utc: datetime | None = None, start_mono_ns: int = 1_000_000_000):
        self._utc0 = start_utc or datetime(2026, 1, 1, tzinfo=UTC)
        self._mono0 = start_mono_ns
        self._mono = start_mono_ns

    def mono_ns(self) -> int:
        return self._mono

    def utc_now(self) -> datetime:
        return self._utc0 + timedelta(microseconds=(self._mono - self._mono0) // 1000)

    def advance(self, seconds: float = 0.0, *, ns: int = 0) -> None:
        self._mono += int(seconds * 1_000_000_000) + ns


def iso_utc(dt: datetime) -> str:
    """UTC ISO-8601 with a trailing Z, microsecond precision."""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
