"""Offline tests for composing the local session API with injected storage."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.session_api import compose_session_api
from backend.session_creation import InMemorySessionCreationStorage


class FixedClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestSessionApi(unittest.TestCase):
    def setUp(self) -> None:
        self.storage = InMemorySessionCreationStorage()
        self.clock = FixedClock(datetime(2028, 1, 1, 12, tzinfo=timezone.utc))
        self.handle = compose_session_api(self.storage, self.storage, self.clock, timedelta(hours=2))

    def post_event(self) -> dict:
        return {"requestContext": {"http": {"method": "POST"}},
                "rawPath": "/api/sessions", "rawQueryString": "", "body": "{}"}

    def get_event(self, reference: str) -> dict:
        return {"requestContext": {"http": {"method": "GET"}},
                "rawPath": "/api/session", "rawQueryString": "",
                "headers": {"X-Demo-Session": reference}}

    def assert_json_response(self, response: dict, status: int, body: dict) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(json.loads(response["body"]), body)
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")

    def test_create_read_unsupported_route_and_expiration(self) -> None:
        reference = "synthetic-composed-reference"
        with (patch("backend.session_creation.generate_session_reference", return_value=reference),
              patch("logging.Logger._log") as log, patch("builtins.print") as output):
            created = self.handle(self.post_event(), object())
            self.assert_json_response(created, 201, {
                "sessionReference": reference, "expiresAt": "2028-01-01T14:00:00Z",
            })
            current = self.handle(self.get_event(reference))
            self.assert_json_response(current, 200, {"current": True, "expiresAt": "2028-01-01T14:00:00Z"})

            unsupported = self.handle({**self.get_event(reference), "rawPath": "/api/orders"}, object())
            self.assert_json_response(unsupported, 404, {
                "error": {"code": "NOT_FOUND", "message": "Not found."},
            })

            self.clock.instant += timedelta(hours=2)
            expired = self.handle(self.get_event(reference), None)
            self.assert_json_response(expired, 401, {
                "error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."},
            })
            self.assertEqual(expired["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')

        session = self.storage.get_session(reference)
        for response in (current, unsupported, expired):
            serialized = json.dumps(response)
            for secret in (reference, session.session_id, session.customer_id, "SESSION#", "CUSTOMER#"):
                self.assertNotIn(secret, serialized)
        log.assert_not_called()
        output.assert_not_called()

    def test_invalid_lifetime_is_rejected_by_existing_service(self) -> None:
        with self.assertRaisesRegex(ValueError, "positive timedelta"):
            compose_session_api(self.storage, self.storage, self.clock, timedelta(0))
