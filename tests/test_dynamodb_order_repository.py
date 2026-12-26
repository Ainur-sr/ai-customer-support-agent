"""Unit tests for scoped DynamoDB order reads without network access."""

from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock

from boto3.dynamodb.conditions import And, BeginsWith, Equals

from backend.domain.order import Order
from backend.dynamodb_order_repository import DynamoDBOrderRepository
from backend.order_repository import OrderRepository


def order_item(session_id: str, customer_id: str, order_id: str, estimate: str | None = None,
               product: str = "Synthetic headphones") -> dict:
    """Build a synthetic DynamoDB order item for offline tests."""
    item = {
        "PK": f"SESSION#{session_id}#CUSTOMER#{customer_id}",
        "SK": f"ORDER#{order_id}",
        "session_id": session_id,
        "customer_id": customer_id,
        "order_id": order_id,
        "product": product,
    }
    if estimate is not None:
        item["delivery_estimate"] = estimate
    return item


class TestDynamoDBOrderRepository(TestCase):
    def setUp(self) -> None:
        self.table = Mock()
        self.repository = DynamoDBOrderRepository(self.table)

    def test_returns_existing_order_with_aware_estimate(self) -> None:
        self.table.get_item.return_value = {"Item": {
            "PK": "SESSION#demo-session-1#CUSTOMER#demo-customer-1",
            "SK": "ORDER#demo-order-1",
            "session_id": "demo-session-1",
            "customer_id": "demo-customer-1",
            "order_id": "demo-order-1",
            "delivery_estimate": "2027-01-10T12:00:00+00:00",
            "product": "Synthetic headphones",
        }}

        result = self.repository.get_order("demo-session-1", "demo-customer-1", "demo-order-1")

        self.assertEqual(result, Order(
            "demo-session-1", "demo-customer-1", "demo-order-1", "Synthetic headphones",
            datetime(2027, 1, 10, 12, tzinfo=timezone.utc),
        ))

    def test_missing_order_returns_none(self) -> None:
        self.table.get_item.return_value = {}

        self.assertIsNone(self.repository.get_order("demo-session-1", "demo-customer-1", "missing"))

    def test_uses_both_scope_identifiers_in_get_item_keys(self) -> None:
        self.table.get_item.return_value = {}

        self.repository.get_order("demo-session-2", "demo-customer-3", "demo-order-4")

        self.table.get_item.assert_called_once_with(
            Key={"PK": "SESSION#demo-session-2#CUSTOMER#demo-customer-3", "SK": "ORDER#demo-order-4"},
            ConsistentRead=True,
        )

    def test_database_error_is_not_treated_as_not_found(self) -> None:
        self.table.get_item.side_effect = RuntimeError("local database unavailable")

        with self.assertRaisesRegex(RuntimeError, "local database unavailable"):
            self.repository.get_order("demo-session-1", "demo-customer-1", "demo-order-1")

    def test_malformed_record_is_not_treated_as_not_found(self) -> None:
        self.table.get_item.return_value = {"Item": {
            "PK": "SESSION#demo-session-2#CUSTOMER#demo-customer-1",
            "SK": "ORDER#demo-order-1",
            "session_id": "demo-session-2",
            "customer_id": "demo-customer-1",
            "order_id": "demo-order-1",
        }}

        with self.assertRaisesRegex(ValueError, "Malformed order"):
            self.repository.get_order("demo-session-1", "demo-customer-1", "demo-order-1")

    def test_naive_delivery_estimate_is_rejected(self) -> None:
        self.table.get_item.return_value = {"Item": {
            "PK": "SESSION#demo-session-1#CUSTOMER#demo-customer-1",
            "SK": "ORDER#demo-order-1",
            "session_id": "demo-session-1",
            "customer_id": "demo-customer-1",
            "order_id": "demo-order-1",
            "product": "Synthetic headphones",
            "delivery_estimate": "2027-01-10T12:00:00",
        }}

        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.repository.get_order("demo-session-1", "demo-customer-1", "demo-order-1")

    def test_list_orders_returns_multiple_sorted_orders(self) -> None:
        self.table.query.return_value = {"Items": [
            order_item("demo-session-1", "demo-customer-1", "order-2"),
            order_item("demo-session-1", "demo-customer-1", "order-1", "2027-01-10T12:00:00+00:00"),
        ]}
        repository: OrderRepository = self.repository

        self.assertEqual(repository.list_orders("demo-session-1", "demo-customer-1"), [
            Order("demo-session-1", "demo-customer-1", "order-1", "Synthetic headphones", datetime(2027, 1, 10, 12, tzinfo=timezone.utc)),
            Order("demo-session-1", "demo-customer-1", "order-2", "Synthetic headphones"),
        ])

    def test_reads_distinct_product_values_from_stored_items(self) -> None:
        self.table.query.return_value = {"Items": [
            order_item("demo-session-1", "demo-customer-1", "order-1", product="Synthetic headphones A"),
            order_item("demo-session-1", "demo-customer-1", "order-2", product="Synthetic headphones B"),
        ]}

        self.assertEqual([order.product for order in self.repository.list_orders("demo-session-1", "demo-customer-1")],
                         ["Synthetic headphones A", "Synthetic headphones B"])

    def test_missing_or_invalid_product_is_rejected(self) -> None:
        for product in (None, "", 123):
            with self.subTest(product=product):
                item = order_item("demo-session-1", "demo-customer-1", "order-1")
                if product is None:
                    del item["product"]
                else:
                    item["product"] = product
                self.table.get_item.return_value = {"Item": item}
                with self.assertRaisesRegex(ValueError, "product"):
                    self.repository.get_order("demo-session-1", "demo-customer-1", "order-1")

    def test_list_orders_returns_empty_list(self) -> None:
        self.table.query.return_value = {"Items": []}

        self.assertEqual(self.repository.list_orders("demo-session-1", "demo-customer-1"), [])

    def test_list_orders_uses_only_scoped_partition_and_order_prefix(self) -> None:
        self.table.query.return_value = {"Items": []}

        self.repository.list_orders("demo-session-2", "demo-customer-3")

        self.table.query.assert_called_once()
        kwargs = self.table.query.call_args.kwargs
        self.assertEqual(set(kwargs), {"KeyConditionExpression", "ConsistentRead"})
        self.assertIs(kwargs["ConsistentRead"], True)
        expression = kwargs["KeyConditionExpression"]
        self.assertIsInstance(expression, And)
        partition, prefix = expression.get_expression()["values"]
        self.assertIsInstance(partition, Equals)
        self.assertEqual(partition.get_expression()["values"][0].name, "PK")
        self.assertEqual(partition.get_expression()["values"][1], "SESSION#demo-session-2#CUSTOMER#demo-customer-3")
        self.assertIsInstance(prefix, BeginsWith)
        self.assertEqual(prefix.get_expression()["values"][0].name, "SK")
        self.assertEqual(prefix.get_expression()["values"][1], "ORDER#")
        self.table.scan.assert_not_called()

    def test_list_orders_follows_all_query_pages(self) -> None:
        cursor = {"PK": "SESSION#demo-session-1#CUSTOMER#demo-customer-1", "SK": "ORDER#order-2"}
        self.table.query.side_effect = [
            {"Items": [order_item("demo-session-1", "demo-customer-1", "order-2")], "LastEvaluatedKey": cursor},
            {"Items": [order_item("demo-session-1", "demo-customer-1", "order-1")]},
        ]

        result = self.repository.list_orders("demo-session-1", "demo-customer-1")

        self.assertEqual([order.order_id for order in result], ["order-1", "order-2"])
        self.assertEqual(self.table.query.call_count, 2)
        self.assertNotIn("ExclusiveStartKey", self.table.query.call_args_list[0].kwargs)
        self.assertEqual(self.table.query.call_args_list[1].kwargs["ExclusiveStartKey"], cursor)

    def test_list_orders_propagates_database_error(self) -> None:
        self.table.query.side_effect = RuntimeError("local database unavailable")

        with self.assertRaisesRegex(RuntimeError, "local database unavailable"):
            self.repository.list_orders("demo-session-1", "demo-customer-1")

    def test_list_orders_rejects_malformed_record(self) -> None:
        self.table.query.return_value = {"Items": [order_item("demo-session-2", "demo-customer-1", "order-1")]}

        with self.assertRaisesRegex(ValueError, "Malformed order"):
            self.repository.list_orders("demo-session-1", "demo-customer-1")