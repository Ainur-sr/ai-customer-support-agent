"""Offline coverage for internal order paging across repository implementations."""

import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from boto3.dynamodb.conditions import And, BeginsWith, Equals

from backend.domain.order import Order
from backend.domain.session import Session
from backend.dynamodb_order_repository import DynamoDBOrderRepository
from backend.order_repository import InMemoryOrderRepository, OrderPage
from backend.session_creation import InMemorySessionCreationStorage


def item(order_id: str, session: str = "session-a", customer: str = "customer-a") -> dict:
    return {"PK": f"SESSION#{session}#CUSTOMER#{customer}", "SK": f"ORDER#{order_id}",
            "session_id": session, "customer_id": customer, "order_id": order_id,
            "product": "Synthetic headphones"}


class TestInMemoryOrderPages(unittest.TestCase):
    def repositories(self, count: int):
        orders = [Order("session-a", "customer-a", f"order-{n:02d}", "Synthetic headphones")
                  for n in range(count)]
        foreign = Order("session-b", "customer-a", "order-00", "Foreign synthetic item")
        other_customer = Order("session-a", "customer-b", "order-00", "Foreign synthetic item")
        storage = InMemorySessionCreationStorage()
        if count >= 2:
            storage.save_session("synthetic-reference-a", Session("session-a", "customer-a",
                                 datetime(2030, 1, 1, tzinfo=timezone.utc)), (orders[0], orders[1]))
        storage._orders.update({(order.session_id, order.customer_id, order.order_id): order
                                for order in (orders + [foreign, other_customer])})
        return InMemoryOrderRepository(orders + [foreign, other_customer]), storage

    def test_empty_small_exact_limit_and_scopes(self) -> None:
        for repository in self.repositories(2):
            with self.subTest(repository=type(repository).__name__):
                self.assertEqual(repository.read_order_page("missing", "customer-a", 2), OrderPage([], None))
                self.assertEqual(len(repository.read_order_page("session-a", "customer-a", 50).orders), 2)
                self.assertIsNone(repository.read_order_page("session-a", "customer-a", 2).after_order_id)
                self.assertEqual(repository.read_order_page("session-b", "customer-a", 1).orders[0].product,
                                 "Foreign synthetic item")
                self.assertEqual(repository.read_order_page("session-a", "customer-b", 1).orders[0].product,
                                 "Foreign synthetic item")

    def test_complete_traversal_and_deleted_cursor(self) -> None:
        for repository in self.repositories(53):
            with self.subTest(repository=type(repository).__name__):
                cursor = None
                ids = []
                while True:
                    page = repository.read_order_page("session-a", "customer-a", 1, cursor)
                    ids.extend(order.order_id for order in page.orders)
                    if page.after_order_id is None:
                        break
                    cursor = page.after_order_id
                self.assertEqual(ids, [f"order-{n:02d}" for n in range(53)])
                first = repository.read_order_page("session-a", "customer-a", 50)
                self.assertEqual(len(first.orders), 50)
                self.assertEqual(first.after_order_id, "order-49")
                self.assertEqual([o.order_id for o in repository.read_order_page(
                    "session-a", "customer-a", 50, first.after_order_id).orders],
                    ["order-50", "order-51", "order-52"])
                self.assertEqual(repository.read_order_page("session-a", "customer-a", 1, "order-00x").orders[0].order_id,
                                 "order-01")

    def test_invalid_limits_and_cursors(self) -> None:
        for repository in self.repositories(2):
            for limit in (True, False, 0, -1, 51, 1.5, "1", None):
                with self.subTest(repository=type(repository).__name__, limit=limit):
                    with self.assertRaises(ValueError):
                        repository.read_order_page("session-a", "customer-a", limit)
            for cursor in ("", 42, True):
                with self.assertRaises(ValueError):
                    repository.read_order_page("session-a", "customer-a", 1, cursor)


class TestDynamoDBOrderPages(unittest.TestCase):
    def setUp(self) -> None:
        self.table = Mock()
        self.repository = DynamoDBOrderRepository(self.table)

    def test_empty_continuation_key_ends_empty_page_without_another_query(self) -> None:
        self.table.query.return_value = {"Items": [], "LastEvaluatedKey": {}}

        self.assertEqual(self.repository.read_order_page("session-a", "customer-a", 1), OrderPage([], None))
        self.table.query.assert_called_once()
        self.table.scan.assert_not_called()

    def test_empty_continuation_key_ends_page_with_orders_without_another_query(self) -> None:
        self.table.query.return_value = {"Items": [item("01"), item("02")], "LastEvaluatedKey": {}}

        page = self.repository.read_order_page("session-a", "customer-a", 2)

        self.assertEqual([order.order_id for order in page.orders], ["01", "02"])
        self.assertIsNone(page.after_order_id)
        self.table.query.assert_called_once()
        self.table.scan.assert_not_called()

    def test_lookahead_ends_at_empty_continuation_key_without_another_query(self) -> None:
        key = {"PK": item("01")["PK"], "SK": "ORDER#01"}
        self.table.query.side_effect = [
            {"Items": [item("01")], "LastEvaluatedKey": key},
            {"Items": [], "LastEvaluatedKey": {}},
        ]

        page = self.repository.read_order_page("session-a", "customer-a", 1)

        self.assertEqual([order.order_id for order in page.orders], ["01"])
        self.assertIsNone(page.after_order_id)
        self.assertEqual(self.table.query.call_count, 2)
        self.assertEqual(self.table.query.call_args_list[1].kwargs["ExclusiveStartKey"], key)
        self.table.scan.assert_not_called()

    def test_empty_exact_boundary_and_additional_database_page(self) -> None:
        self.table.query.return_value = {"Items": []}
        self.assertEqual(self.repository.read_order_page("session-a", "customer-a", 1), OrderPage([], None))
        key = {"PK": item("01")["PK"], "SK": "ORDER#01"}
        self.table.query.reset_mock()
        self.table.query.side_effect = [
            {"Items": [item("01")], "LastEvaluatedKey": key},
            {"Items": []},
        ]
        self.assertEqual(self.repository.read_order_page("session-a", "customer-a", 1).after_order_id, None)
        self.assertEqual(self.table.query.call_count, 2)
        self.assertEqual(self.table.query.call_args.kwargs["ExclusiveStartKey"], key)
        self.table.query.side_effect = [
            {"Items": [item("01")], "LastEvaluatedKey": key},
            {"Items": [item("02")]},
        ]
        page = self.repository.read_order_page("session-a", "customer-a", 1)
        self.assertEqual([order.order_id for order in page.orders], ["01"])
        self.assertEqual(page.after_order_id, "01")
        first_query = self.table.query.call_args_list[-2].kwargs
        self.assertEqual(first_query["Limit"], 2)
        self.assertIs(first_query["ConsistentRead"], True)
        expression = first_query["KeyConditionExpression"]
        self.assertIsInstance(expression, And)
        partition, prefix = expression.get_expression()["values"]
        self.assertIsInstance(partition, Equals)
        self.assertEqual(partition.get_expression()["values"][1], key["PK"])
        self.assertIsInstance(prefix, BeginsWith)
        self.assertEqual(prefix.get_expression()["values"][1], "ORDER#")
        self.table.scan.assert_not_called()

    def test_query_traverses_multiple_pages_and_rejects_nonprogressing_results(self) -> None:
        first_key = {"PK": item("01")["PK"], "SK": "ORDER#01"}
        second_key = {"PK": item("02")["PK"], "SK": "ORDER#02"}
        self.table.query.side_effect = [
            {"Items": [item("01")], "LastEvaluatedKey": first_key},
            {"Items": [item("02")], "LastEvaluatedKey": second_key},
            {"Items": [item("03")]},
        ]
        page = self.repository.read_order_page("session-a", "customer-a", 2)
        self.assertEqual([order.order_id for order in page.orders], ["01", "02"])
        self.assertEqual(page.after_order_id, "02")
        self.assertEqual([call.kwargs["Limit"] for call in self.table.query.call_args_list], [3, 2, 1])
        self.table.query.reset_mock()
        self.table.query.side_effect = [
            {"Items": [item("01")], "LastEvaluatedKey": first_key},
            {"Items": [item("01")], "LastEvaluatedKey": first_key},
        ]
        with self.assertRaises(ValueError):
            self.repository.read_order_page("session-a", "customer-a", 1)
        self.assertEqual(self.table.query.call_count, 2)
        self.table.scan.assert_not_called()

    def test_cursor_reconstructed_from_trusted_scope_and_stored_data_validated(self) -> None:
        self.table.query.return_value = {"Items": [item("03")]}
        page = self.repository.read_order_page("session-a", "customer-a", 50, "02")
        self.assertEqual([order.order_id for order in page.orders], ["03"])
        self.assertEqual(self.table.query.call_args.kwargs["ExclusiveStartKey"],
                         {"PK": item("02")["PK"], "SK": "ORDER#02"})
        self.assertEqual(self.table.query.call_args.kwargs["Limit"], 51)
        self.table.query.return_value = {"Items": [item("03", "session-b")]}
        with self.assertRaisesRegex(ValueError, "Malformed order"):
            self.repository.read_order_page("session-a", "customer-a", 1)
        self.table.scan.assert_not_called()

    def test_rejects_invalid_limits_and_continuation_keys_without_looping(self) -> None:
        for limit in (True, 0, 51, "1", None):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.repository.read_order_page("session-a", "customer-a", limit)
        self.table.query.assert_not_called()
        for key in ({"PK": item("01")["PK"], "SK": "ORDER#00"},
                    {"PK": "foreign", "SK": "ORDER#01"}, {"PK": item("01")["PK"]},
                    {"PK": item("01")["PK"], "SK": "OTHER#01"}):
            with self.subTest(key=key):
                self.table.query.reset_mock()
                self.table.query.return_value = {"Items": [item("01")], "LastEvaluatedKey": key}
                with self.assertRaises(ValueError):
                    self.repository.read_order_page("session-a", "customer-a", 1)
                self.table.query.assert_called_once()
        self.table.scan.assert_not_called()
