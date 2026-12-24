"""Unit tests for the in-memory order repository."""

from datetime import datetime, timezone
import unittest

from backend.domain.order import Order
from backend.order_repository import InMemoryOrderRepository, OrderRepository


class TestInMemoryOrderRepository(unittest.TestCase):
    """Verify lookup isolation for synthetic session and customer data."""

    def test_existing_order_is_returned(self) -> None:
        estimate = datetime(2026, 3, 3, 10, 0, tzinfo=timezone.utc)
        order = Order("demo-session-1", "demo-customer-1", "demo-order-1", estimate)
        repository: OrderRepository = InMemoryOrderRepository([order])

        self.assertEqual(repository.get_order("demo-session-1", "demo-customer-1", "demo-order-1"), order)
        self.assertEqual(order.delivery_estimate, estimate)

    def test_missing_order_returns_none(self) -> None:
        order = Order("demo-session-1", "demo-customer-1", "demo-order-1")
        repository = InMemoryOrderRepository([order])

        self.assertIsNone(repository.get_order("demo-session-1", "demo-customer-1", "missing-order"))

    def test_same_order_id_in_different_sessions_does_not_mix_orders(self) -> None:
        first = Order("demo-session-1", "demo-customer-1", "demo-order-1")
        second = Order("demo-session-2", "demo-customer-1", "demo-order-1")
        repository = InMemoryOrderRepository([first, second])

        self.assertIs(repository.get_order("demo-session-1", "demo-customer-1", "demo-order-1"), first)
        self.assertIs(repository.get_order("demo-session-2", "demo-customer-1", "demo-order-1"), second)

    def test_same_order_id_for_different_customers_does_not_mix_orders(self) -> None:
        first = Order("demo-session-1", "demo-customer-1", "demo-order-1")
        second = Order("demo-session-1", "demo-customer-2", "demo-order-1")
        repository = InMemoryOrderRepository([first, second])

        self.assertIs(repository.get_order("demo-session-1", "demo-customer-1", "demo-order-1"), first)
        self.assertIs(repository.get_order("demo-session-1", "demo-customer-2", "demo-order-1"), second)

    def test_list_orders_returns_multiple_orders_sorted_by_order_id(self) -> None:
        later = Order("demo-session-1", "demo-customer-1", "demo-order-2")
        earlier = Order("demo-session-1", "demo-customer-1", "demo-order-1")
        repository: OrderRepository = InMemoryOrderRepository([later, earlier])

        self.assertEqual(repository.list_orders("demo-session-1", "demo-customer-1"), [earlier, later])

    def test_list_orders_excludes_orders_from_another_session(self) -> None:
        expected = Order("demo-session-1", "demo-customer-1", "demo-order-1")
        other = Order("demo-session-2", "demo-customer-1", "demo-order-2")
        repository = InMemoryOrderRepository([other, expected])

        self.assertEqual(repository.list_orders("demo-session-1", "demo-customer-1"), [expected])

    def test_list_orders_excludes_orders_from_another_customer(self) -> None:
        expected = Order("demo-session-1", "demo-customer-1", "demo-order-1")
        other = Order("demo-session-1", "demo-customer-2", "demo-order-2")
        repository = InMemoryOrderRepository([other, expected])

        self.assertEqual(repository.list_orders("demo-session-1", "demo-customer-1"), [expected])

    def test_list_orders_returns_empty_list_when_scope_has_no_orders(self) -> None:
        other = Order("demo-session-2", "demo-customer-2", "demo-order-1")
        repository = InMemoryOrderRepository([other])

        self.assertEqual(repository.list_orders("demo-session-1", "demo-customer-1"), [])


if __name__ == "__main__":
    unittest.main()