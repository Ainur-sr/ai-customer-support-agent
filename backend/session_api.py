"""Compose the local session API without an HTTP server or Lambda entry point.

The resulting callable has no admission controls or rate limiting and must
not be exposed publicly.
"""

from datetime import timedelta
from typing import Any, Callable, Mapping

from backend.domain.clock import Clock
from backend.http_session_dispatcher import dispatch_session_request
from backend.order_page_token_store import InMemoryOrderPageTokenStore
from backend.order_repository import OrderRepository
from backend.order_service import OrderService
from backend.session_creation import SessionCreationService, SessionCreationStorage
from backend.session_repository import SessionRepository
from backend.session_service import SessionValidationService


def compose_session_api(
    storage: SessionCreationStorage, repository: SessionRepository, clock: Clock, lifetime: timedelta,
    order_repository: OrderRepository | None = None,
    page_token_store: InMemoryOrderPageTokenStore | None = None,
) -> Callable[[Mapping[str, Any], Any], dict[str, Any]]:
    """Return a local callable; listing requires orders and a shared token store."""
    if page_token_store is not None and order_repository is None:
        raise ValueError("An order repository is required with a page token store")
    creator = SessionCreationService(storage, clock, lifetime)
    validator = SessionValidationService(repository, clock)
    orders = (
        OrderService(validator, order_repository, page_token_store)
        if order_repository is not None else None
    )

    def handle(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        return dispatch_session_request(
            event, creator, validator, orders, enable_order_list=page_token_store is not None,
        )

    return handle
