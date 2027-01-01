"""Create isolated synthetic demo sessions using injected local storage."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Protocol
from uuid import uuid4

from backend.domain.clock import Clock
from backend.domain.order import Order
from backend.domain.session import Session
from backend.order_repository import OrderPage, page_from_orders, validate_page_request
from backend.session_reference import generate_session_reference


@dataclass(frozen=True)
class SessionCreationResult:
    """Return creation details without revealing the bearer reference in repr."""

    reference: str = field(repr=False)
    expires_at: datetime


class SessionCreationStorage(Protocol):
    """Persist a complete session and its orders as one operation."""

    def save_session(self, reference: str, session: Session, orders: tuple[Order, Order]) -> None:
        """Save all records or raise without publishing a partial session."""
        ...


class InMemorySessionCreationStorage:
    """Process-local, non-durable storage; not suitable for public deployment.

    Raw references exist in process memory to support local lookups. This is
    not a substitute for digest-keyed persistent storage or distributed writes.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._orders: dict[tuple[str, str, str], Order] = {}

    def save_session(self, reference: str, session: Session, orders: tuple[Order, Order]) -> None:
        """Reject collisions and publish both new maps only after validation."""
        if not reference or reference in self._sessions:
            raise ValueError("Session reference unavailable")
        if any(existing.session_id == session.session_id or existing.customer_id == session.customer_id
               for existing in self._sessions.values()):
            raise ValueError("Session scope unavailable")
        if len(orders) != 2 or len({order.order_id for order in orders}) != 2:
            raise ValueError("Expected two distinct synthetic orders")
        keys = []
        for order in orders:
            if (order.session_id, order.customer_id) != (session.session_id, session.customer_id):
                raise ValueError("Order scope does not match session")
            key = (order.session_id, order.customer_id, order.order_id)
            if key in self._orders:
                raise ValueError("Order already exists")
            keys.append(key)
        sessions = {**self._sessions, reference: session}
        stored_orders = {**self._orders, **dict(zip(keys, orders))}
        self._sessions, self._orders = sessions, stored_orders

    def get_session(self, reference: str) -> Session | None:
        """Look up a local session by its reference."""
        return self._sessions.get(reference)

    def get_order(self, session_id: str, customer_id: str, order_id: str) -> Order | None:
        """Look up an order within the trusted scope."""
        return self._orders.get((session_id, customer_id, order_id))

    def list_orders(self, session_id: str, customer_id: str) -> list[Order]:
        """List only orders in the trusted scope, sorted by identifier."""
        return sorted(
            (order for (stored_session, stored_customer, _), order in self._orders.items()
             if (stored_session, stored_customer) == (session_id, customer_id)),
            key=lambda order: order.order_id,
        )

    def read_order_page(
        self, session_id: str, customer_id: str, limit: int, after_order_id: str | None = None,
    ) -> OrderPage:
        """Read an internal page without authenticating the trusted scope."""
        validate_page_request(limit, after_order_id)
        return page_from_orders(self.list_orders(session_id, customer_id), limit, after_order_id)


class SessionCreationService:
    """Create local synthetic data and return a reference only after saving."""

    def __init__(self, storage: SessionCreationStorage, clock: Clock, lifetime: timedelta) -> None:
        if not isinstance(lifetime, timedelta) or lifetime <= timedelta(0):
            raise ValueError("Session lifetime must be a positive timedelta")
        self._storage = storage
        self._clock = clock
        self._lifetime = lifetime

    def create_session(self) -> str:
        """Create one session and return its bearer reference for existing callers."""
        return self.create_session_details().reference

    def create_session_details(self) -> SessionCreationResult:
        """Create one scoped session and return its details after saving."""
        now = self._clock.now()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Clock must return a timezone-aware datetime")
        now = now.astimezone(timezone.utc)
        session_id = f"demo-session-{uuid4().hex}"
        customer_id = f"demo-customer-{uuid4().hex}"
        session = Session(session_id, customer_id, now + self._lifetime)
        orders = (
            Order(session_id, customer_id, f"synthetic-headphones-a-{uuid4().hex}",
                  "Synthetic headphones A", now + timedelta(hours=48)),
            Order(session_id, customer_id, f"synthetic-headphones-b-{uuid4().hex}",
                  "Synthetic headphones B", now + timedelta(hours=72)),
        )
        reference = generate_session_reference()
        self._storage.save_session(reference, session, orders)
        return SessionCreationResult(reference, session.expires_at)
