"""Opt-in HTTP session-read integration test using a disposable DynamoDB Local table."""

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
from backend.http_session import handle_session_request
from backend.session_creation import SessionCreationService
from backend.session_service import SessionValidationService


class FixedClock:
    """Share deterministic creation and validation time."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalHttpSession(unittest.TestCase):
    """Use only a unique temporary table; never access the seeded Shop table."""

    def setUp(self) -> None:
        self.table_name = f"TestHttpSession{uuid4().hex}"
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
        self.creator = SessionCreationService(
            DynamoDBSessionCreationStorage(self.client, self.table_name), self.clock, timedelta(hours=2),
        )
        self.repository = DynamoDBSessionRepository(table)
        self.validator = SessionValidationService(self.repository, self.clock)

    def _delete_test_table(self) -> None:
        self.client.delete_table(TableName=self.table_name)
        self.client.get_waiter("table_not_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )

    def _read(self, reference: str) -> dict:
        return handle_session_request({
            "requestContext": {"http": {"method": "GET"}},
            "rawPath": "/api/session",
            "rawQueryString": "",
            "headers": {"X-Demo-Session": reference},
        }, self.validator)

    def _assert_private(self, response: dict, references: tuple[str, ...], internal_ids: tuple[str, ...]) -> None:
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        serialized = json.dumps(response)
        for secret in (*references, *internal_ids, "SESSION#", "CUSTOMER#", "PK", "SK"):
            self.assertNotIn(secret, serialized)

    def test_created_sessions_are_scoped_and_expire_through_http(self) -> None:
        first = self.creator.create_session()
        first_session = self.repository.get_session(first)
        self.assertIsNotNone(first_session)
        first_200 = self._read(first)
        self.assertEqual(first_200["statusCode"], 200)
        self.assertEqual(json.loads(first_200["body"]), {
            "current": True, "expiresAt": "2028-01-01T14:00:00Z",
        })

        unknown = self._read("synthetic-unknown-reference")
        self.assertEqual(unknown["statusCode"], 401)
        self.assertEqual(json.loads(unknown["body"]), {
            "error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."},
        })
        self.assertEqual(unknown["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')

        self.clock.instant = datetime(2028, 1, 1, 13, tzinfo=timezone.utc)
        second = self.creator.create_session()
        second_session = self.repository.get_session(second)
        self.assertIsNotNone(second_session)
        self.assertNotEqual(first_session.session_id, second_session.session_id)
        self.clock.instant = first_session.expires_at
        expired = self._read(first)
        self.assertEqual(expired, unknown)
        second_200 = self._read(second)
        self.assertEqual(second_200["statusCode"], 200)
        self.assertEqual(json.loads(second_200["body"]), {
            "current": True, "expiresAt": "2028-01-01T15:00:00Z",
        })
        references = (first, second, "synthetic-unknown-reference")
        internal_ids = (first_session.session_id, first_session.customer_id,
                        second_session.session_id, second_session.customer_id)
        for response in (first_200, unknown, expired, second_200):
            self._assert_private(response, references, internal_ids)
