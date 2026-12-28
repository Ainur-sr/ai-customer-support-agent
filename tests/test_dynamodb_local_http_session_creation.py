"""Opt-in POST-to-GET integration using a disposable DynamoDB Local table."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.dynamodb_session_creation_storage import DynamoDBSessionCreationStorage
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.http_session import handle_session_request
from backend.http_session_creation import handle_session_creation_request
from backend.session_creation import SessionCreationService
from backend.session_service import SessionValidationService


class FixedClock:
    """Share a deterministic instant between creation and validation."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalHttpSessionCreation(unittest.TestCase):
    """Exercise both local HTTP adapters without touching the Shop table."""

    def setUp(self) -> None:
        self.table_name = f"TestPostGetSession{uuid4().hex}"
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

    def _create(self, body: str = "{}", service: SessionCreationService | None = None) -> dict:
        return handle_session_creation_request({
            "requestContext": {"http": {"method": "POST"}},
            "rawPath": "/api/sessions",
            "rawQueryString": "",
            "body": body,
        }, self.creator if service is None else service)

    def _read(self, reference: str) -> dict:
        return handle_session_request({
            "requestContext": {"http": {"method": "GET"}},
            "rawPath": "/api/session",
            "rawQueryString": "",
            "headers": {"X-Demo-Session": reference},
        }, self.validator)

    def test_post_then_get_expiration_and_invalid_creation(self) -> None:
        first_post = self._create()
        self.assertEqual(first_post["statusCode"], 201)
        self.assertEqual(first_post["headers"], {
            "Content-Type": "application/json", "Cache-Control": "no-store",
        })
        first_body = json.loads(first_post["body"])
        self.assertEqual(set(first_body), {"sessionReference", "expiresAt"})
        self.assertEqual(first_body["expiresAt"], "2028-01-01T14:00:00Z")
        first_reference = first_body["sessionReference"]
        self.assertIsInstance(first_reference, str)
        self.assertTrue(first_reference)
        first_session = self.repository.get_session(first_reference)
        self.assertIsNotNone(first_session)

        first_get = self._read(first_reference)
        self.assertEqual(first_get["statusCode"], 200)
        self.assertEqual(json.loads(first_get["body"]), {
            "current": True, "expiresAt": first_body["expiresAt"],
        })

        self.clock.instant = datetime(2028, 1, 1, 13, tzinfo=timezone.utc)
        second_post = self._create()
        self.assertEqual(second_post["statusCode"], 201)
        self.assertEqual(second_post["headers"]["Cache-Control"], "no-store")
        second_body = json.loads(second_post["body"])
        self.assertEqual(set(second_body), {"sessionReference", "expiresAt"})
        self.assertEqual(second_body["expiresAt"], "2028-01-01T15:00:00Z")
        second_reference = second_body["sessionReference"]
        self.assertIsInstance(second_reference, str)
        self.assertTrue(second_reference)
        self.assertNotEqual(first_reference, second_reference)
        second_session = self.repository.get_session(second_reference)
        self.assertIsNotNone(second_session)

        self.clock.instant = first_session.expires_at
        expired = self._read(first_reference)
        unknown = self._read("synthetic-unknown-reference")
        for response in (expired, unknown):
            self.assertEqual(response["statusCode"], 401)
            self.assertEqual(json.loads(response["body"]), {
                "error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."},
            })
            self.assertEqual(response["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        self.assertEqual(expired["statusCode"], unknown["statusCode"])
        self.assertEqual(expired["body"], unknown["body"])
        self.assertEqual(expired["headers"]["WWW-Authenticate"], unknown["headers"]["WWW-Authenticate"])

        second_get = self._read(second_reference)
        self.assertEqual(second_get["statusCode"], 200)
        self.assertEqual(json.loads(second_get["body"]), {
            "current": True, "expiresAt": second_body["expiresAt"],
        })
        for response in (first_get, expired, unknown, second_get):
            self.assertEqual(response["headers"]["Content-Type"], "application/json")
            self.assertEqual(response["headers"]["Cache-Control"], "no-store")
            serialized = json.dumps(response)
            for secret in (first_reference, second_reference, first_session.session_id,
                           first_session.customer_id, second_session.session_id, second_session.customer_id,
                           "SESSION#", "CUSTOMER#", "PK", "SK"):
                self.assertNotIn(secret, serialized)

        guarded_creator = Mock(spec=SessionCreationService, wraps=self.creator)
        invalid = self._create(body='{"unexpected":"synthetic-value"}', service=guarded_creator)
        self.assertEqual(invalid["statusCode"], 400)
        self.assertEqual(invalid["headers"]["Cache-Control"], "no-store")
        self.assertEqual(json.loads(invalid["body"]), {
            "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
        })
        guarded_creator.create_session_details.assert_not_called()
