"""Access orders using only the scope of a validated demo session."""

from backend.domain.order import Order
from backend.order_repository import OrderPage, OrderRepository
from backend.session_service import SessionValidationService


class OrderService:
    """Validate the presented reference before every order repository access."""

    def __init__(self, sessions: SessionValidationService, orders: OrderRepository) -> None:
        self._sessions = sessions
        self._orders = orders

    def validate_session(self, reference: str) -> None:
        """Validate the reference without accessing the order repository."""
        self._sessions.validate(reference)

    def get_order(self, session_reference: str, order_id: str) -> Order | None:
        """Return a scoped order or None for both missing and foreign orders."""
        session = self._sessions.validate(session_reference)
        return self._orders.get_order(session.session_id, session.customer_id, order_id)

    def list_orders(self, session_reference: str) -> list[Order]:
        """Return orders in the validated session and customer scope."""
        session = self._sessions.validate(session_reference)
        return self._orders.list_orders(session.session_id, session.customer_id)

    def read_order_page(
        self, session_reference: str, limit: int, after_order_id: str | None = None,
    ) -> OrderPage:
        """Validate the session on each internal page read before accessing orders."""
        session = self._sessions.validate(session_reference)
        return self._orders.read_order_page(session.session_id, session.customer_id, limit, after_order_id)