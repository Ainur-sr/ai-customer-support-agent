"""Compose the local session API without an HTTP server or Lambda entry point.

The resulting callable has no admission controls or rate limiting and must
not be exposed publicly.
"""

from datetime import timedelta
from typing import Any, Callable, Mapping

from backend.domain.clock import Clock
from backend.http_session_dispatcher import dispatch_session_request
from backend.session_creation import SessionCreationService, SessionCreationStorage
from backend.session_repository import SessionRepository
from backend.session_service import SessionValidationService


def compose_session_api(
    storage: SessionCreationStorage, repository: SessionRepository, clock: Clock, lifetime: timedelta,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """Return a local event/context callable backed by injected dependencies."""
    creator = SessionCreationService(storage, clock, lifetime)
    validator = SessionValidationService(repository, clock)

    def handle(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        return dispatch_session_request(event, creator, validator)

    return handle
