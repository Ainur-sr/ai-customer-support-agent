"""Deterministic tests for session validation without external services."""

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock

from backend.domain.session import Session
from backend.session_repository import InMemorySessionRepository, SessionRepository
from backend.session_service import InvalidSessionError, SessionRepositoryError, SessionValidationService


class FakeClock:
    """Return a fixed instant to test expiration boundaries."""

    def __init__(self, current: datetime) -> None:
        self.current = current

    def now(self) -> datetime:
        return self.current


class TestSessionValidationService(unittest.TestCase):
    def setUp(self) -> None:
        self.expiration = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)
        self.reference = "opaque-test-reference"
        self.session = Session("demo-session-1", "demo-customer-1", self.expiration)
        self.repository: SessionRepository = InMemorySessionRepository({self.reference: self.session})
        self.clock = FakeClock(self.expiration - timedelta(minutes=1))
        self.service = SessionValidationService(self.repository, self.clock)

    def test_valid_session_returns_trusted_scope(self) -> None:
        result = self.service.validate(self.reference)

        self.assertEqual((result.session_id, result.customer_id), ("demo-session-1", "demo-customer-1"))

    def test_unknown_reference_has_the_same_external_error_as_expired(self) -> None:
        with self.assertRaises(InvalidSessionError) as unknown:
            self.service.validate("other-opaque-reference")
        self.clock.current = self.expiration
        with self.assertRaises(InvalidSessionError) as expired:
            self.service.validate(self.reference)

        self.assertEqual(str(unknown.exception), str(expired.exception))
        self.assertNotIn(self.reference, str(expired.exception))
        self.assertNotIn("other-opaque-reference", str(unknown.exception))

    def test_session_one_microsecond_before_expiration_is_valid(self) -> None:
        self.clock.current = self.expiration - timedelta(microseconds=1)

        self.assertIs(self.service.validate(self.reference), self.session)

    def test_session_exactly_at_expiration_is_rejected(self) -> None:
        self.clock.current = self.expiration

        with self.assertRaises(InvalidSessionError):
            self.service.validate(self.reference)

    def test_expired_session_is_rejected(self) -> None:
        self.clock.current = self.expiration + timedelta(seconds=1)

        with self.assertRaises(InvalidSessionError):
            self.service.validate(self.reference)

    def test_naive_stored_expiration_fails_closed(self) -> None:
        session = Session("demo-session-1", "demo-customer-1", datetime(2027, 1, 10, 12))
        service = SessionValidationService(InMemorySessionRepository({self.reference: session}), self.clock)

        with self.assertRaisesRegex(ValueError, "timezone-aware") as error:
            service.validate(self.reference)
        self.assertNotIn(self.reference, str(error.exception))

    def test_invalid_stored_expiration_fails_closed(self) -> None:
        session = Session("demo-session-1", "demo-customer-1", "invalid")  # type: ignore[arg-type]
        service = SessionValidationService(InMemorySessionRepository({self.reference: session}), self.clock)

        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            service.validate(self.reference)

    def test_repository_failure_is_not_masked(self) -> None:
        repository = Mock(spec=SessionRepository)
        repository.get_session.side_effect = RuntimeError(f"repository unavailable for {self.reference}")
        service = SessionValidationService(repository, self.clock)

        with self.assertRaises(SessionRepositoryError) as error:
            service.validate(self.reference)
        self.assertEqual(str(error.exception), "Session lookup failed")
        self.assertNotIn(self.reference, str(error.exception))