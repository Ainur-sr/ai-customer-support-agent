"""Validate demo session references before using their trusted scope."""

from datetime import datetime

from backend.domain.clock import Clock
from backend.domain.session import Session
from backend.session_repository import SessionRepository


class InvalidSessionError(Exception):
    """The presented session is not available for customer access."""


class SessionRepositoryError(Exception):
    """The session lookup failed without disclosing the presented reference."""


class SessionValidationService:
    """Resolve a reference and enforce expiration using an injected clock."""

    def __init__(self, repository: SessionRepository, clock: Clock) -> None:
        self._repository = repository
        self._clock = clock

    def validate(self, reference: str) -> Session:
        """Return trusted session and customer IDs only for a live session.

        An unknown or expired reference gets the same external error.
        Malformed stored data and repository failures are not treated as absence.
        """
        try:
            session = self._repository.get_session(reference)
        except Exception:
            raise SessionRepositoryError("Session lookup failed") from None
        if session is None:
            raise InvalidSessionError("Session unavailable")

        expiration = session.expires_at
        if not isinstance(expiration, datetime) or expiration.tzinfo is None or expiration.utcoffset() is None:
            raise ValueError("Stored session expiration must be a timezone-aware datetime")

        now = self._clock.now()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Clock must return a timezone-aware datetime")
        if now >= expiration:
            raise InvalidSessionError("Session unavailable")
        return session