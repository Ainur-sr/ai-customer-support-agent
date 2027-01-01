"""Deterministic tests for session-scoped order access."""

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock

from backend.domain.order import Order
from backend.domain.session import Session
from backend.order_repository import InMemoryOrderRepository, OrderPage, OrderRepository
from backend.order_service import OrderService
from backend.session_repository import InMemorySessionRepository, SessionRepository
from backend.session_service import InvalidSessionError, SessionRepositoryError, SessionValidationService


class FakeClock:
    """Provide a fixed time for session validation."""

    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


class TestOrderService(unittest.TestCase):
    def setUp(self) -> None:
        self.reference = "opaque-test-reference"
        self.expiration = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)
        self.clock = FakeClock(self.expiration - timedelta(minutes=1))
        session_repository = InMemorySessionRepository({
            self.reference: Session("demo-session-1", "demo-customer-1", self.expiration),
        })
        self.sessions = SessionValidationService(session_repository, self.clock)
        self.own_order = Order("demo-session-1", "demo-customer-1", "demo-order-1", "Synthetic headphones A")
        self.other_session_order = Order("demo-session-2", "demo-customer-1", "demo-order-2", "Synthetic headphones B")
        self.other_customer_order = Order("demo-session-1", "demo-customer-2", "demo-order-3", "Synthetic headphones C")
        self.orders = InMemoryOrderRepository([
            self.own_order, self.other_session_order, self.other_customer_order,
        ])
        self.service = OrderService(self.sessions, self.orders)

    def test_valid_session_retrieves_own_order(self) -> None:
        self.assertIs(self.service.get_order(self.reference, "demo-order-1"), self.own_order)

    def test_validate_session_delegates_without_order_repository_access(self) -> None:
        sessions = Mock(spec=SessionValidationService)
        orders = Mock(spec=OrderRepository)
        service = OrderService(sessions, orders)

        self.assertIsNone(service.validate_session(self.reference))
        sessions.validate.assert_called_once_with(self.reference)
        orders.get_order.assert_not_called()
        orders.list_orders.assert_not_called()

    def test_validate_session_preserves_unknown_expired_and_repository_errors(self) -> None:
        orders = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, orders)
        with self.assertRaises(InvalidSessionError):
            service.validate_session("unknown-reference")
        self.clock.current = self.expiration
        with self.assertRaises(InvalidSessionError):
            service.validate_session(self.reference)

        repository = Mock(spec=SessionRepository)
        repository.get_session.side_effect = RuntimeError("session repository unavailable")
        broken_service = OrderService(SessionValidationService(repository, self.clock), orders)
        with self.assertRaises(SessionRepositoryError):
            broken_service.validate_session(self.reference)
        orders.get_order.assert_not_called()
        orders.list_orders.assert_not_called()

    def test_valid_session_lists_only_own_orders(self) -> None:
        self.assertEqual(self.service.list_orders(self.reference), [self.own_order])

    def test_page_returns_only_trusted_scope_and_revalidates_for_next_page(self) -> None:
        next_order = Order("demo-session-1", "demo-customer-1", "demo-order-4", "Synthetic headphones D")
        orders = InMemoryOrderRepository([
            self.own_order, next_order, self.other_session_order, self.other_customer_order,
        ])
        sessions = Mock(spec=SessionValidationService, wraps=self.sessions)
        service = OrderService(sessions, orders)

        first = service.read_order_page(self.reference, 1)
        self.assertEqual(first, OrderPage([self.own_order], "demo-order-1"))
        second = service.read_order_page(self.reference, 1, first.after_order_id)
        self.assertEqual(second, OrderPage([next_order], None))
        self.assertEqual(sessions.validate.call_count, 2)
        sessions.validate.assert_any_call(self.reference)

    def test_page_passes_only_validated_scope_limit_and_cursor_and_returns_result_unchanged(self) -> None:
        orders = Mock(spec=OrderRepository)
        expected = OrderPage([self.own_order], "demo-order-1")
        orders.read_order_page.return_value = expected
        sessions = Mock(spec=SessionValidationService, wraps=self.sessions)
        service = OrderService(sessions, orders)

        self.assertIs(service.read_order_page(self.reference, 50, "previous-order"), expected)
        sessions.validate.assert_called_once_with(self.reference)
        orders.read_order_page.assert_called_once_with(
            "demo-session-1", "demo-customer-1", 50, "previous-order",
        )
        orders.get_order.assert_not_called()
        orders.list_orders.assert_not_called()

    def test_unknown_or_expired_session_never_reads_a_page_even_with_invalid_arguments(self) -> None:
        orders = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, orders)

        for limit, cursor in ((1, None), (True, ""), (0, None)):
            with self.subTest(limit=limit, cursor=cursor):
                with self.assertRaises(InvalidSessionError):
                    service.read_order_page("unknown-reference", limit, cursor)
        self.clock.current = self.expiration
        for limit, cursor in ((1, None), (51, "")):
            with self.subTest(limit=limit, cursor=cursor):
                with self.assertRaises(InvalidSessionError):
                    service.read_order_page(self.reference, limit, cursor)
        orders.read_order_page.assert_not_called()

    def test_expiration_between_pages_prevents_second_repository_read(self) -> None:
        orders = Mock(spec=OrderRepository)
        first_page = OrderPage([self.own_order], self.own_order.order_id)
        orders.read_order_page.return_value = first_page
        service = OrderService(self.sessions, orders)

        self.assertIs(service.read_order_page(self.reference, 1), first_page)
        self.clock.current = self.expiration
        with self.assertRaises(InvalidSessionError):
            service.read_order_page(self.reference, 1, first_page.after_order_id)
        orders.read_order_page.assert_called_once_with("demo-session-1", "demo-customer-1", 1, None)

    def test_page_propagates_session_lookup_failure_without_order_read(self) -> None:
        repository = Mock(spec=SessionRepository)
        repository.get_session.side_effect = RuntimeError("session lookup failed")
        orders = Mock(spec=OrderRepository)
        service = OrderService(SessionValidationService(repository, self.clock), orders)

        with self.assertRaises(SessionRepositoryError):
            service.read_order_page(self.reference, 1)
        orders.read_order_page.assert_not_called()

    def test_page_propagates_repository_failure(self) -> None:
        orders = Mock(spec=OrderRepository)
        failure = RuntimeError("order page read failed")
        orders.read_order_page.side_effect = failure
        service = OrderService(self.sessions, orders)

        with self.assertRaises(RuntimeError) as caught:
            service.read_order_page(self.reference, 1)
        self.assertIs(caught.exception, failure)
        orders.read_order_page.assert_called_once_with("demo-session-1", "demo-customer-1", 1, None)

    def test_foreign_order_has_same_result_as_missing_order(self) -> None:
        for order_id in ("demo-order-2", "demo-order-3", "missing-order"):
            with self.subTest(order_id=order_id):
                self.assertIsNone(self.service.get_order(self.reference, order_id))

    def test_missing_session_never_accesses_order_repository(self) -> None:
        orders = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, orders)

        with self.assertRaises(InvalidSessionError):
            service.get_order("unknown-reference", "demo-order-1")
        with self.assertRaises(InvalidSessionError):
            service.list_orders("unknown-reference")
        orders.get_order.assert_not_called()
        orders.list_orders.assert_not_called()

    def test_expired_session_never_accesses_order_repository(self) -> None:
        self.clock.current = self.expiration
        orders = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, orders)

        with self.assertRaises(InvalidSessionError):
            service.get_order(self.reference, "demo-order-1")
        with self.assertRaises(InvalidSessionError):
            service.list_orders(self.reference)
        orders.get_order.assert_not_called()
        orders.list_orders.assert_not_called()

    def test_session_repository_failure_is_propagated_without_order_lookup(self) -> None:
        repository = Mock(spec=SessionRepository)
        repository.get_session.side_effect = RuntimeError("session repository unavailable")
        orders = Mock(spec=OrderRepository)
        service = OrderService(SessionValidationService(repository, self.clock), orders)

        with self.assertRaises(SessionRepositoryError):
            service.get_order(self.reference, "demo-order-1")
        with self.assertRaises(SessionRepositoryError):
            service.list_orders(self.reference)
        orders.get_order.assert_not_called()
        orders.list_orders.assert_not_called()

    def test_order_repository_failures_are_propagated(self) -> None:
        orders = Mock(spec=OrderRepository)
        orders.get_order.side_effect = RuntimeError("order lookup failed")
        orders.list_orders.side_effect = RuntimeError("order listing failed")
        service = OrderService(self.sessions, orders)

        with self.assertRaisesRegex(RuntimeError, "order lookup failed"):
            service.get_order(self.reference, "demo-order-1")
        with self.assertRaisesRegex(RuntimeError, "order listing failed"):
            service.list_orders(self.reference)
        orders.get_order.assert_called_once_with("demo-session-1", "demo-customer-1", "demo-order-1")
        orders.list_orders.assert_called_once_with("demo-session-1", "demo-customer-1")