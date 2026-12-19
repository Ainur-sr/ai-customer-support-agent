"""Unit tests for backend.domain.clock."""

from datetime import datetime, timedelta, timezone
import unittest

from backend.domain.clock import Clock, SystemClock


class FakeClock:
    """Fake clock returning a fixed timezone-aware datetime."""

    def __init__(self, fixed_now: datetime) -> None:
        self._fixed_now = fixed_now

    def now(self) -> datetime:
        return self._fixed_now


class TestClock(unittest.TestCase):
    """Unit tests for Clock implementations."""

    def test_system_clock_now_returns_timezone_aware_utc_datetime(self) -> None:
        clock: Clock = SystemClock()
        current = clock.now()

        self.assertIsInstance(current, datetime)
        self.assertIsNotNone(current.tzinfo)
        self.assertEqual(current.utcoffset(), timedelta(0))

    def test_fake_clock_returns_fixed_datetime(self) -> None:
        fixed_now = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)
        clock: Clock = FakeClock(fixed_now)

        result = clock.now()

        self.assertEqual(result, fixed_now)
        self.assertIsNotNone(result.tzinfo)
        self.assertEqual(result.utcoffset(), timedelta(0))


if __name__ == "__main__":
    unittest.main()
