"""Clock abstraction for deterministic time access."""

from datetime import datetime, timezone
from typing import Protocol


class Clock(Protocol):
    """Protocol providing the current timezone-aware datetime."""

    def now(self) -> datetime:
        """Return the current datetime."""
        ...


class SystemClock:
    """System clock returning the current UTC datetime."""

    def now(self) -> datetime:
        """Return the current timezone-aware UTC datetime."""
        return datetime.now(timezone.utc)
