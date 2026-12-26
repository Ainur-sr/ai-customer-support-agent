"""Opt-in, read-only integration checks against the local synthetic Shop dataset."""

import os
from datetime import timedelta
import unittest

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.dynamodb_order_repository import DynamoDBOrderRepository
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.order_service import OrderService
from backend.session_service import InvalidSessionError, SessionValidationService
from scripts.seed_shop_orders import ORDERS
from scripts.seed_shop_sessions import ENDPOINT, EXPIRES_AT, LOCAL_SESSIONS, TABLE_NAME, session_item


class FixedClock:
    """Return a deterministic instant for session validation."""

    def __init__(self, instant):
        self.instant = instant

    def now(self):
        return self.instant


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalIntegration(unittest.TestCase):
    """Exercise real repositories and services without changing local data."""

    @classmethod
    def setUpClass(cls) -> None:
        # Never allow the opt-in tests to use a configurable or default AWS endpoint.
        if ENDPOINT != "http://127.0.0.1:8000":
            raise AssertionError("Integration tests require the fixed DynamoDB Local endpoint")
        resource = boto3.resource(
            "dynamodb",
            endpoint_url="http://127.0.0.1:8000",
            region_name="us-east-1",
            aws_access_key_id="local",
            aws_secret_access_key="local",
            config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
        )
        cls.table = resource.Table(TABLE_NAME)
        try:
            cls.table.load()
            for reference, session_id, customer_id in LOCAL_SESSIONS:
                expected = session_item(reference, session_id, customer_id)
                actual = cls.table.get_item(
                    Key={"PK": expected["PK"], "SK": expected["SK"]}, ConsistentRead=True
                ).get("Item")
                if actual != expected:
                    raise AssertionError(
                        f"Required local session seed record missing or different: {session_id}; "
                        "run scripts/seed_shop_sessions.py against DynamoDB Local"
                    )
            for expected in ORDERS:
                actual = cls.table.get_item(
                    Key={"PK": expected["PK"], "SK": expected["SK"]}, ConsistentRead=True
                ).get("Item")
                if actual != expected:
                    raise AssertionError(
                        f"Required local order seed record missing or different: {expected['order_id']}; "
                        "run scripts/seed_shop_orders.py against DynamoDB Local"
                    )
        except (BotoCoreError, ClientError) as error:
            raise AssertionError(
                "DynamoDB Local or the Shop table is unavailable at http://127.0.0.1:8000; "
                "start the local database and seed it before running integration tests"
            ) from None

    def setUp(self) -> None:
        self.clock = FixedClock(EXPIRES_AT - timedelta(microseconds=1))
        self.service = OrderService(
            SessionValidationService(DynamoDBSessionRepository(self.table), self.clock),
            DynamoDBOrderRepository(self.table),
        )

    def test_session_one_lists_two_orders(self) -> None:
        orders = self.service.list_orders(LOCAL_SESSIONS[0][0])
        self.assertEqual([order.order_id for order in orders], [item["order_id"] for item in ORDERS[:2]])
        self.assertEqual([order.product for order in orders], [item["product"] for item in ORDERS[:2]])
        self.assertEqual([order.delivery_estimate.isoformat() for order in orders],
                         [item["delivery_estimate"] for item in ORDERS[:2]])

    def test_session_two_lists_control_order(self) -> None:
        orders = self.service.list_orders(LOCAL_SESSIONS[1][0])
        self.assertEqual([order.order_id for order in orders], [ORDERS[2]["order_id"]])
        self.assertEqual(orders[0].product, ORDERS[2]["product"])
        self.assertEqual(orders[0].delivery_estimate.isoformat(), ORDERS[2]["delivery_estimate"])

    def test_session_one_cannot_retrieve_session_two_order(self) -> None:
        self.assertIsNone(self.service.get_order(LOCAL_SESSIONS[0][0], ORDERS[2]["order_id"]))

    def test_session_rejected_exactly_at_expiration(self) -> None:
        self.clock.instant = EXPIRES_AT
        with self.assertRaises(InvalidSessionError):
            self.service.list_orders(LOCAL_SESSIONS[0][0])