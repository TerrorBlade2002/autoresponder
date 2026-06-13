"""Clock abstraction. Time is read ONLY through a Clock so tests can fast-forward
the +1-day follow-up and closure instantly — no real sleeping, ever.

- SystemClock: real wall-clock (production).
- FrozenClock: controllable; advance() moves time forward deterministically.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta


class Clock(ABC):
    @abstractmethod
    def now(self) -> datetime:
        """Current time as a timezone-aware UTC datetime."""


class SystemClock(Clock):
    def now(self) -> datetime:
        return datetime.now(UTC)


class FrozenClock(Clock):
    """Test clock. Starts at a fixed instant; advance() moves it forward."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(
        self, *, seconds: int = 0, minutes: int = 0, hours: int = 0, days: int = 0
    ) -> datetime:
        self._now = self._now + timedelta(
            seconds=seconds, minutes=minutes, hours=hours, days=days
        )
        return self._now

    def set(self, when: datetime) -> None:
        self._now = when
