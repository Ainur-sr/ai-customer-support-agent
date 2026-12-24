"""Order lookup interface and in-memory implementation."""

from typing import Iterable, Protocol

from backend.domain.order import Order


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