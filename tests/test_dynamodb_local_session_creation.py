"""Opt-in transaction tests using disposable DynamoDB Local tables only."""

import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.dynamodb_order_repository import DynamoDBOrderRepository
from backend.dynamodb_session_creation_storage import DynamoDBSessionCreationStorage
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.order_service import OrderService
from backend.session_creation import SessionCreationService
from backend.session_service import SessionValidationService


class FixedClock:
    """Provide deterministic creation and validation time."""

    def now(self) -> datetime:
        return datetime(2028, 1, 1, tzinfo=timezone.utc)


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalSessionCreation(unittest.TestCase):
    """Never access the seeded Shop table or an AWS endpoint."""

    def setUp(self) -> None:
        self.table_name = f"TestSessionCreation{uuid4().hex}"
        config = Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0})
        connection = dict(
            endpoint_url="http://127.0.0.1:8000", region_name="us-east-1",
            aws_access_key_id="local", aws_secret_access_key="local", config=config,
        )
        self.client = boto3.client("dynamodb", **connection)
        try:
            self.client.create_table(
                TableName=self.table_name,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        except (BotoCoreError, ClientError, OSError) as error:
            raise AssertionError(
                "DynamoDB Local unavailable at http://127.0.0.1:8000; "
                "start the local database before running integration tests"
            ) from None
        self.addCleanup(self._delete_test_table)
        self.client.get_waiter("table_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10}
        )
        self.table = boto3.resource("dynamodb", **connection).Table(self.table_name)
        self.clock = FixedClock()
        self.creator = SessionCreationService(
            DynamoDBSessionCreationStorage(self.client, self.table_name),
            self.clock, timedelta(hours=2),
        )
        self.sessions = DynamoDBSessionRepository(self.table)
        self.orders = DynamoDBOrderRepository(self.table)

    def _delete_test_table(self) -> None:
        self.client.delete_table(TableName=self.table_name)
        self.client.get_waiter("table_not_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10}
        )

    def _get_item(self, pk: str, sk: str) -> dict | None:
        return self.table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True).get("Item")

    def test_successful_creation_is_readable_without_storing_reference(self) -> None:
        reference = self.creator.create_session()
        validator = SessionValidationService(self.sessions, self.clock)
        session = validator.validate(reference)
        service = OrderService(validator, self.orders)
        orders = service.list_orders(reference)
        self.assertEqual(len(orders), 2)
        self.assertEqual({order.order_id.split("-")[2] for order in orders}, {"a", "b"})
        self.assertEqual([order.product for order in orders], ["Synthetic headphones A", "Synthetic headphones B"])
        self.assertEqual([order.delivery_estimate for order in orders], [
            self.clock.now() + timedelta(hours=48), self.clock.now() + timedelta(hours=72),
        ])
        for order in orders:
            self.assertEqual(service.get_order(reference, order.order_id), order)
            stored = self._get_item(
                f"SESSION#{session.session_id}#CUSTOMER#{session.customer_id}", f"ORDER#{order.order_id}"
            )
            self.assertEqual(stored["product"], order.product)
            self.assertEqual(stored["delivery_estimate"], order.delivery_estimate.isoformat())
        item = self._get_item(f"SESSION#{sha256(reference.encode('utf-8')).hexdigest()}", "META")
        self.assertIsNotNone(item)
        self.assertEqual((item["session_id"], item["customer_id"]),
                         (session.session_id, session.customer_id))
        self.assertEqual(item["expires_at"], (self.clock.now() + timedelta(hours=2)).isoformat())
        self.assertNotIn(reference, repr(item))

    def test_order_key_conflict_rolls_back_entire_transaction(self) -> None:
        identifiers = [UUID(int=n) for n in range(1, 5)]
        session_id = f"demo-session-{identifiers[0].hex}"
        customer_id = f"demo-customer-{identifiers[1].hex}"
        scope = f"SESSION#{session_id}#CUSTOMER#{customer_id}"
        first_sk = f"ORDER#synthetic-headphones-a-{identifiers[2].hex}"
        second_sk = f"ORDER#synthetic-headphones-b-{identifiers[3].hex}"
        existing = {"PK": scope, "SK": first_sk, "marker": "synthetic-existing-record"}
        self.table.put_item(Item=existing, ConditionExpression="attribute_not_exists(PK)")
        reference = "synthetic-transaction-conflict-reference"
        session_pk = f"SESSION#{sha256(reference.encode('utf-8')).hexdigest()}"

        with (
            patch("backend.session_creation.uuid4", side_effect=identifiers),
            patch("backend.session_creation.generate_session_reference", return_value=reference),
        ):
            with self.assertRaises(ClientError) as failure:
                self.creator.create_session()
        self.assertEqual(failure.exception.response["Error"]["Code"], "TransactionCanceledException")
        self.assertEqual(self._get_item(scope, first_sk), existing)
        self.assertIsNone(self._get_item(session_pk, "META"))
        self.assertIsNone(self._get_item(scope, second_sk))