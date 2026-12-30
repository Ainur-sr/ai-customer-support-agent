"""Order lookup interface and in-memory implementation."""

from dataclasses import dataclass
from typing import Iterable, Protocol

from backend.domain.order import Order


@dataclass(frozen=True)
class OrderPage:
    """Internal ordered page; the cursor is an order ID, not a public token."""

    orders: list[Order]
    after_order_id: str | None


def validate_page_request(limit: int, after_order_id: str | None) -> None:
    """Reject invalid internal page arguments before reading storage."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Order page limit must be an integer from 1 to 50")
    if after_order_id is not None and (not isinstance(after_order_id, str) or not after_order_id):
        raise ValueError("Order page cursor must be a non-empty order ID")


def page_from_orders(orders: Iterable[Order], limit: int, after_order_id: str | None = None) -> OrderPage:
    """Page locally stored orders in identifier order within a supplied scope."""
    validate_page_request(limit, after_order_id)
    available = sorted(
        (order for order in orders if after_order_id is None or order.order_id > after_order_id),
        key=lambda order: order.order_id,
    )[:limit + 1]
    selected = available[:limit]
    return OrderPage(selected, selected[-1].order_id if len(available) > limit else None)


class OrderRepository(Protocol):
    """Look up orders within a scope already validated by the calling service.

    This repository does not authenticate sessions or authorize access.
    """

    def get_order(self, session_id: str, customer_id: str, order_id: str) -> Order | None:
        """Return the scoped order, or None if it is absent."""
        ...

    def list_orders(self, session_id: str, customer_id: str) -> list[Order]:
        """Return orders belonging to the validated session and customer scope."""
        ...

    def read_order_page(
        self, session_id: str, customer_id: str, limit: int, after_order_id: str | None = None,
    ) -> OrderPage:
        """Return a bounded internal page within the caller's trusted scope."""
        ...


class InMemoryOrderRepository:
    """Store synthetic orders by session, customer, and order identifier.

    Local order listings are sorted by order_id.
    """

    def __init__(self, orders: Iterable[Order] = ()) -> None:
        self._orders = {
            (order.session_id, order.customer_id, order.order_id): order
            for order in orders
        }

    def get_order(self, session_id: str, customer_id: str, order_id: str) -> Order | None:
        """Return an order only when all three identifiers match."""
        return self._orders.get((session_id, customer_id, order_id))

    def list_orders(self, session_id: str, customer_id: str) -> list[Order]:
        """Return only scoped orders, sorted by order_id for local use."""
        return sorted(
            (
                order
                for (stored_session, stored_customer, _), order in self._orders.items()
                if stored_session == session_id and stored_customer == customer_id
            ),
            key=lambda order: order.order_id,
        )

    def read_order_page(
        self, session_id: str, customer_id: str, limit: int, after_order_id: str | None = None,
    ) -> OrderPage:
        """Read a bounded page from the trusted session/customer scope."""
        validate_page_request(limit, after_order_id)
        return page_from_orders(self.list_orders(session_id, customer_id), limit, after_order_id)