"""Access orders using only the scope of a validated demo session."""

from dataclasses import dataclass, field

from backend.domain.order import Order
from backend.order_page_token_store import InMemoryOrderPageTokenStore
from backend.order_page_representation import public_order_fields
from backend.order_repository import OrderPage, OrderRepository, validate_page_request
from backend.session_service import SessionValidationService


@dataclass(frozen=True)
class TokenizedOrderPage:
    """Internal page with an opaque continuation token, not an HTTP response."""

    orders: list[Order]
    next_page_token: str | None = field(repr=False)


class OrderService:
    """Validate the presented reference before every order repository access."""

    def __init__(
        self, sessions: SessionValidationService, orders: OrderRepository,
        page_tokens: InMemoryOrderPageTokenStore | None = None,
    ) -> None:
        self._sessions = sessions
        self._orders = orders
        self._page_tokens = page_tokens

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

    def read_order_page_with_token(
        self, session_reference: str, limit: int, page_token: str | None = None,
    ) -> TokenizedOrderPage:
        """Validate once, read a scoped page, and issue an opaque continuation."""
        session = self._sessions.validate(session_reference)
        validate_page_request(limit, None)
        if self._page_tokens is None:
            raise RuntimeError("Order page token store is not configured")
        cursor = (
            self._page_tokens.resolve(page_token, session.session_id, session.customer_id, limit)
            if page_token is not None else None
        )
        page = self._orders.read_order_page(session.session_id, session.customer_id, limit, cursor)
        if (not isinstance(page, OrderPage) or not isinstance(page.orders, list)
                or len(page.orders) > limit):
            raise ValueError("Invalid scoped order page")
        validate_page_request(limit, page.after_order_id)
        for order in page.orders:
            if (not isinstance(order, Order) or
                    (order.session_id, order.customer_id) != (session.session_id, session.customer_id)):
                raise ValueError("Invalid scoped order page")
            public_order_fields(order)
        next_token = (
            self._page_tokens.issue(
                session.session_id, session.customer_id, page.after_order_id, limit, session.expires_at,
            ) if page.after_order_id is not None else None
        )
        return TokenizedOrderPage(page.orders, next_token)