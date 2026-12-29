"""Opt-in composition test using only a disposable DynamoDB Local table."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.dynamodb_session_creation_storage import DynamoDBSessionCreationStorage
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.session_api import compose_session_api


class FixedClock:
    """Provide a shared deterministic time for both session services."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalSessionApi(unittest.TestCase):
    """Exercise the composed local API without accessing the Shop table."""

    def setUp(self) -> None:
        self.table_name = f"TestComposedSessionApi{uuid4().hex}"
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
        self.repository = DynamoDBSessionRepository(table)
        self.handle = compose_session_api(
            DynamoDBSessionCreationStorage(self.client, self.table_name),
            self.repository, self.clock, timedelta(hours=2),
        )

    def _delete_test_table(self) -> None:
        self.client.delete_table(TableName=self.table_name)
        self.client.get_waiter("table_not_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )

    def _get_event(self, reference: str) -> dict:
        return {
            "requestContext": {"http": {"method": "GET"}},
            "rawPath": "/api/session", "rawQueryString": "",
            "headers": {"X-Demo-Session": reference},
        }

    def _assert_response(self, response: dict, status: int, payload: dict) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(json.loads(response["body"]), payload)
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")

    def test_composed_post_get_expiration_and_unsupported_route(self) -> None:
        created = self.handle({
            "requestContext": {"http": {"method": "POST"}},
            "rawPath": "/api/sessions", "rawQueryString": "", "body": "{}",
        }, None)
        self.assertEqual(created["statusCode"], 201)
        self.assertEqual(created["headers"], {
            "Content-Type": "application/json", "Cache-Control": "no-store",
        })
        creation_body = json.loads(created["body"])
        self.assertEqual(set(creation_body), {"sessionReference", "expiresAt"})
        self.assertEqual(creation_body["expiresAt"], "2028-01-01T14:00:00Z")
        reference = creation_body["sessionReference"]
        self.assertIsInstance(reference, str)
        self.assertTrue(reference)
        session = self.repository.get_session(reference)
        self.assertIsNotNone(session)

        current = self.handle(self._get_event(reference))
        self._assert_response(current, 200, {"current": True, "expiresAt": creation_body["expiresAt"]})

        self.clock.instant = session.expires_at
        expired = self.handle(self._get_event(reference), None)
        unknown = self.handle(self._get_event("synthetic-unknown-reference"))
        for response in (expired, unknown):
            self._assert_response(response, 401, {
                "error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."},
            })
            self.assertEqual(response["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        self.assertEqual(expired["statusCode"], unknown["statusCode"])
        self.assertEqual(expired["body"], unknown["body"])
        self.assertEqual(expired["headers"]["WWW-Authenticate"], unknown["headers"]["WWW-Authenticate"])

        unsupported = self.handle({**self._get_event(reference), "rawPath": "/api/orders"})
        self._assert_response(unsupported, 404, {"error": {"code": "NOT_FOUND", "message": "Not found."}})

        for response in (current, expired, unknown):
            serialized = json.dumps(response)
            for secret in (reference, session.session_id, session.customer_id, "SESSION#", "CUSTOMER#", "PK", "SK"):
                self.assertNotIn(secret, serialized)
