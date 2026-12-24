"""Session lookup interface and in-memory implementation for local tests."""

from typing import Mapping, Protocol

from backend.domain.session import Session


class SessionRepository(Protocol):
    """Look up a stored session by its presented opaque reference."""

    def get_session(self, reference: str) -> Session | None:
        """Return the stored session or None if the reference is unknown."""
        ...


class InMemorySessionRepository:
    """Store demo sessions by reference without performing validation."""

    def __init__(self, sessions: Mapping[str, Session] | None = None) -> None:
        self._sessions = dict(sessions or {})

    def get_session(self, reference: str) -> Session | None:
        """Return the matching session, or None if it is absent."""
        return self._sessions.get(reference)