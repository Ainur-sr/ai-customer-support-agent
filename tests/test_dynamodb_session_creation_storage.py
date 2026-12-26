"""Offline checks for atomic, digest-keyed session creation writes."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import unittest
from unittest.mock import Mock, patch

from backend.domain.order import Order
from backend.domain.session import Session
from backend.dynamodb_order_repository import DynamoDBOrderRepository
from backend.dynamodb_session_creation_storage import DynamoDBSessionCreationStorage
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.session_creation import SessionCreationService


class TestDynamoDBSessionCreationStorage(unittest.TestCase):
    def setUp(self) -> None:
        self.reference = "synthetic-unit-test-bearer"
        self.session = Session(
            "demo-session-test", "demo-customer-test",
            datetime(2028, 2, 1, 12, tzinfo=timezone.utc),
        )
        self.orders = (
            Order("demo-session-test", "demo-customer-test", "synthetic-headphones-a-test",
                  "Synthetic headphones A", datetime(2028, 1, 1, 12, tzinfo=timezone.utc)),
            Order("demo-session-test", "demo-customer-test", "synthetic-headphones-b-test",
                  "Synthetic headphones B", datetime(2028, 1, 2, 12, tzinfo=timezone.utc)),
        )
        self.client = Mock()
        self.storage = DynamoDBSessionCreationStorage(self.client, "Shop")

    def test_single_transaction_has_digest_session_and_two_scoped_orders(self) -> None:
        self.storage.save_session(self.reference, self.session, self.orders)

        self.client.transact_write_items.assert_called_once()
        writes = self.client.transact_write_items.call_args.kwargs["TransactItems"]
        self.assertEqual(len(writes), 3)
        for write in writes:
            self.assertEqual(write["Put"]["TableName"], "Shop")
            self.assertEqual(
                write["Put"]["ConditionExpression"],
                "attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        items = [{name: value["S"] for name, value in write["Put"]["Item"].items()} for write in writes]
        digest = sha256(self.reference.encode("utf-8")).hexdigest()
        self.assertEqual(items[0], {
            "PK": f"SESSION#{digest}", "SK": "META", "session_id": self.session.session_id,
            "customer_id": self.session.customer_id, "expires_at": self.session.expires_at.isoformat(),
        })
        scope = "SESSION#demo-session-test#CUSTOMER#demo-customer-test"
        for item, order in zip(items[1:], self.orders):
            self.assertEqual(item, {
                "PK": scope, "SK": f"ORDER#{order.order_id}", "session_id": order.session_id,
                "customer_id": order.customer_id, "order_id": order.order_id, "product": order.product,
                "delivery_estimate": order.delivery_estimate.isoformat(),
            })
        self.assertNotIn(self.reference, repr(writes))

        # The existing resource-based readers can parse the low-level items after decoding.
        table = Mock()
        table.get_item.side_effect = [{"Item": items[0]}, {"Item": items[1]}, {"Item": items[2]}]
        self.assertEqual(DynamoDBSessionRepository(table).get_session(self.reference), self.session)
        reader = DynamoDBOrderRepository(table)
        for order in self.orders:
            self.assertEqual(reader.get_order(self.session.session_id, self.session.customer_id, order.order_id), order)

    def test_order_products_are_taken_from_orders_not_tuple_positions(self) -> None:
        reversed_orders = (self.orders[1], self.orders[0])
        self.storage.save_session(self.reference, self.session, reversed_orders)
        items = [write["Put"]["Item"] for write in self.client.transact_write_items.call_args.kwargs["TransactItems"][1:]]
        self.assertEqual([item["product"]["S"] for item in items],
                         [order.product for order in reversed_orders])
        self.assertEqual([item["delivery_estimate"]["S"] for item in items],
                         [order.delivery_estimate.isoformat() for order in reversed_orders])

    def test_reference_is_never_sent_as_item_or_logged(self) -> None:
        with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
            self.storage.save_session(self.reference, self.session, self.orders)
        self.assertNotIn(self.reference, repr(self.client.transact_write_items.call_args))
        log.assert_not_called()
        output.assert_not_called()

    def test_transaction_failure_propagates_to_creation_service(self) -> None:
        self.client.transact_write_items.side_effect = RuntimeError("transaction cancelled")
        clock = Mock()
        clock.now.return_value = datetime(2028, 1, 1, tzinfo=timezone.utc)
        creator = SessionCreationService(self.storage, clock, timedelta(days=1))
        with patch("backend.session_creation.generate_session_reference", return_value=self.reference):
            with self.assertRaisesRegex(RuntimeError, "transaction cancelled"):
                creator.create_session()
        self.client.transact_write_items.assert_called_once()

    def test_duplicate_order_key_fails_before_transaction(self) -> None:
        with self.assertRaisesRegex(ValueError, "Two distinct orders"):
            self.storage.save_session(self.reference, self.session, (self.orders[0], self.orders[0]))
        self.client.transact_write_items.assert_not_called()