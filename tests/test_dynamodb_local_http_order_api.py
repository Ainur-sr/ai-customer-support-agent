"""Opt-in composed order API integration test using a disposable DynamoDB Local table."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.dynamodb_order_repository import DynamoDBOrderRepository
from backend.dynamodb_session_creation_storage import DynamoDBSessionCreationStorage
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.order_page_token_store import InMemoryOrderPageTokenStore
from backend.session_api import compose_session_api


class FixedClock:
    """Share deterministic creation and validation time."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalHttpOrderApi(unittest.TestCase):
    """Exercise real transaction, session lookup, and scoped order lookup locally."""

    def setUp(self) -> None:
        self.table_name = f"TestComposedOrderApi{uuid4().hex}"
        connection = dict(
            endpoint_url="http://127.0.0.1:8000",
            region_name="us-east-1",
            aws_access_key_id="local",
            aws_secret_access_key="local",
            config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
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
        except (BotoCoreError, ClientError, OSError):
            raise AssertionError(
                "DynamoDB Local unavailable at http://127.0.0.1:8000; start the local database"
            ) from None
        self.addCleanup(self._delete_test_table)
        self.client.get_waiter("table_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )
        table = boto3.resource("dynamodb", **connection).Table(self.table_name)
        self.clock = FixedClock(datetime(2028, 1, 1, 12, tzinfo=timezone.utc))
        self.sessions = DynamoDBSessionRepository(table)
        self.orders = DynamoDBOrderRepository(table)
        self.table = table
        self.handle = compose_session_api(
            DynamoDBSessionCreationStorage(self.client, self.table_name),
            self.sessions, self.clock, timedelta(hours=2), order_repository=self.orders,
        )

    def _delete_test_table(self) -> None:
        self.client.delete_table(TableName=self.table_name)
        self.client.get_waiter("table_not_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )

    def _create(self) -> dict:
        return self.handle({
            "requestContext": {"http": {"method": "POST"}},
            "rawPath": "/api/sessions", "rawQueryString": "", "body": "{}",
        })

    def _order_event(self, reference: str, order_id: str) -> dict:
        return {
            "requestContext": {"http": {"method": "GET"}},
            "rawPath": f"/api/orders/{order_id}", "rawQueryString": "",
            "headers": {"X-Demo-Session": reference},
        }

    def _list_event(self, reference: str, query: str = "limit=1") -> dict:
        return {
            "requestContext": {"http": {"method": "GET"}},
            "rawPath": "/api/orders", "rawQueryString": query,
            "headers": {"X-Demo-Session": reference},
        }

    def _assert_response(self, response: dict, status: int, payload: dict) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(json.loads(response["body"]), payload)
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")

    def _fixture_order(self, reference: str) -> tuple:
        """Read a generated order from this test table without an HTTP listing route."""
        session = self.sessions.get_session(reference)
        self.assertIsNotNone(session)
        scope = f"SESSION#{session.session_id}#CUSTOMER#{session.customer_id}"
        result = self.table.query(
            KeyConditionExpression=Key("PK").eq(scope) & Key("SK").begins_with("ORDER#"),
            ConsistentRead=True,
        )
        self.assertEqual(len(result["Items"]), 2)
        order_id = result["Items"][0]["order_id"]
        order = self.orders.get_order(session.session_id, session.customer_id, order_id)
        self.assertIsNotNone(order)
        return session, order

    def test_composed_post_then_scoped_get_and_expiration(self) -> None:
        first_post = self._create()
        self.assertEqual(first_post["statusCode"], 201)
        self.assertEqual(first_post["headers"]["Cache-Control"], "no-store")
        first_body = json.loads(first_post["body"])
        self.assertEqual(set(first_body), {"sessionReference", "expiresAt"})
        first_reference = first_body["sessionReference"]
        self.assertEqual(first_body["expiresAt"], "2028-01-01T14:00:00Z")
        first_session, first_order = self._fixture_order(first_reference)

        success = self.handle(self._order_event(first_reference, first_order.order_id))
        self._assert_response(success, 200, {
            "orderId": first_order.order_id,
            "product": first_order.product,
            "deliveryEstimate": "2028-01-03T12:00:00Z",
        })
        self.assertEqual(set(json.loads(success["body"])), {"orderId", "product", "deliveryEstimate"})

        second_post = self._create()
        self.assertEqual(second_post["statusCode"], 201)
        second_reference = json.loads(second_post["body"])["sessionReference"]
        second_session, second_order = self._fixture_order(second_reference)
        foreign = self.handle(self._order_event(first_reference, second_order.order_id))
        missing = self.handle(self._order_event(first_reference, "synthetic-missing-order"))
        self.assertEqual(foreign, missing)
        self._assert_response(missing, 404, {
            "error": {"code": "ORDER_NOT_FOUND", "message": "Order not found."},
        })

        unknown_event = self._order_event("synthetic-unknown-reference", first_order.order_id)
        unknown = self.handle(unknown_event)
        self._assert_response(unknown, 401, {
            "error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."},
        })
        self.assertEqual(unknown["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        invalid_requests = ({"body": "synthetic-invalid-body"}, {"rawQueryString": "unexpected=1"})
        for invalid in invalid_requests:
            self.assertEqual(self.handle({**unknown_event, **invalid}), unknown)
            self._assert_response(self.handle({**self._order_event(first_reference, first_order.order_id),
                                               **invalid}), 400, {
                "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
            })

        self.clock.instant = first_session.expires_at
        expired = self.handle(self._order_event(first_reference, first_order.order_id))
        self.assertEqual(expired, unknown)
        for invalid in invalid_requests:
            self.assertEqual(self.handle({**self._order_event(first_reference, first_order.order_id),
                                          **invalid}), unknown)

        for response in (success, foreign, missing, unknown, expired):
            serialized = json.dumps(response)
            for private in (first_reference, second_reference, first_session.session_id,
                            first_session.customer_id, second_session.session_id,
                            second_session.customer_id, "SESSION#", "CUSTOMER#", "ORDER#", "PK", "SK"):
                self.assertNotIn(private, serialized)

    def test_composed_order_list_pagination_scope_and_expiration(self) -> None:
        self.handle = compose_session_api(
            DynamoDBSessionCreationStorage(self.client, self.table_name),
            self.sessions, self.clock, timedelta(hours=2), order_repository=self.orders,
            page_token_store=InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=5), 10),
        )
        first_created = self._create()
        self.assertEqual(first_created["statusCode"], 201)
        first_reference = json.loads(first_created["body"])["sessionReference"]
        first_session, first_order = self._fixture_order(first_reference)
        second_created = self._create()
        self.assertEqual(second_created["statusCode"], 201)
        second_reference = json.loads(second_created["body"])["sessionReference"]
        second_session, _ = self._fixture_order(second_reference)

        # Database-key names are allowed inside an opaque token value.
        synthetic_token = "PKSK" + "a" * 39
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=synthetic_token):
            first = self.handle(self._list_event(first_reference))
        first_body = json.loads(first["body"])
        token = first_body["nextPageToken"]
        self.assertEqual(token, synthetic_token)
        self.assertRegex(token, r"\A[A-Za-z0-9_-]{43}\Z")
        self._assert_response(first, 200, {"orders": [{
            "orderId": first_order.order_id, "product": "Synthetic headphones A",
            "deliveryEstimate": "2028-01-03T12:00:00Z",
        }], "nextPageToken": token})
        next_event = self._list_event(first_reference, f"limit=1&pageToken={token}")
        last = self.handle(next_event)
        self.assertEqual(last["statusCode"], 200)
        last_body = json.loads(last["body"])
        self.assertEqual(set(last_body), {"orders", "nextPageToken"})
        self.assertIsNone(last_body["nextPageToken"])
        self.assertEqual(len(last_body["orders"]), 1)
        last_order = last_body["orders"][0]
        self.assertEqual(set(last_order), {"orderId", "product", "deliveryEstimate"})
        self.assertEqual(last_order["product"], "Synthetic headphones B")
        self.assertEqual(last_order["deliveryEstimate"], "2028-01-04T12:00:00Z")
        self.assertNotEqual(last_order["orderId"], first_order.order_id)
        self.assertEqual(self.handle(next_event), last)
        self._assert_response(self.handle(self._order_event(first_reference, last_order["orderId"])),
                              200, last_order)
        other = self.handle(self._list_event(second_reference, ""))
        self.assertEqual(other["statusCode"], 200)
        other_orders = json.loads(other["body"])["orders"]
        self.assertEqual(len(other_orders), 2)
        self.assertTrue({item["orderId"] for item in other_orders}.isdisjoint(
            {first_order.order_id, last_order["orderId"]},
        ))

        invalid = {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}}
        self._assert_response(self.handle(self._list_event(second_reference, f"limit=1&pageToken={token}")),
                              400, invalid)
        unknown = self.handle(self._list_event("synthetic-unknown-reference"))
        self._assert_response(unknown, 401, {
            "error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."},
        })
        self.assertEqual(unknown["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        self.clock.instant += timedelta(minutes=5)
        self._assert_response(self.handle(next_event), 400, invalid)
        self.clock.instant = first_session.expires_at
        self.assertEqual(self.handle(next_event), unknown)
        self.assertEqual(self.handle(self._list_event(first_reference, "limit=0")), unknown)

        for response in (first, last, other, unknown):
            payload = json.loads(response["body"])
            if "orders" in payload:
                self.assertEqual(set(payload), {"orders", "nextPageToken"})
                for order in payload["orders"]:
                    self.assertEqual(set(order), {"orderId", "product", "deliveryEstimate"})
            for private in (first_reference, second_reference, first_session.session_id,
                            first_session.customer_id, second_session.session_id,
                            second_session.customer_id, "SESSION#", "CUSTOMER#"):
                self.assertNotIn(private, json.dumps(response))
