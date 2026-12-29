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

    def order_event(self, reference: str, order_id: str) -> dict:
        return {**self.get_event(reference), "rawPath": f"/api/orders/{order_id}"}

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

    def test_order_route_requires_injected_repository(self) -> None:
        reference = "synthetic-optional-reference"
        with patch("backend.session_creation.generate_session_reference", return_value=reference):
            created = self.handle(self.post_event())
        self.assertEqual(created["statusCode"], 201)
        session = self.storage.get_session(reference)
        order = self.storage.list_orders(session.session_id, session.customer_id)[0]
        response = self.handle(self.order_event(reference, order.order_id))
        self.assert_json_response(response, 404, {"error": {"code": "NOT_FOUND", "message": "Not found."}})
        for private in (reference, session.session_id, session.customer_id):
            self.assertNotIn(private, json.dumps(response))

    def test_injected_order_repository_round_trip_scope_and_authentication(self) -> None:
        handle = compose_session_api(
            self.storage, self.storage, self.clock, timedelta(hours=2), order_repository=self.storage,
        )
        first_reference = "synthetic-first-reference"
        second_reference = "synthetic-second-reference"
        with (patch("backend.session_creation.generate_session_reference",
                    side_effect=(first_reference, second_reference)),
              patch("logging.Logger._log") as log, patch("builtins.print") as output):
            first_created = handle(self.post_event(), None)
            second_created = handle(self.post_event())
            self.assert_json_response(first_created, 201, {
                "sessionReference": first_reference, "expiresAt": "2028-01-01T14:00:00Z",
            })
            self.assert_json_response(second_created, 201, {
                "sessionReference": second_reference, "expiresAt": "2028-01-01T14:00:00Z",
            })
            first_session = self.storage.get_session(first_reference)
            second_session = self.storage.get_session(second_reference)
            first_order = self.storage.list_orders(first_session.session_id, first_session.customer_id)[0]
            second_order = self.storage.list_orders(second_session.session_id, second_session.customer_id)[0]

            current = handle(self.get_event(first_reference))
            self.assert_json_response(current, 200, {"current": True, "expiresAt": "2028-01-01T14:00:00Z"})
            success = handle(self.order_event(first_reference, first_order.order_id))
            self.assert_json_response(success, 200, {
                "orderId": first_order.order_id, "product": first_order.product,
                "deliveryEstimate": "2028-01-03T12:00:00Z",
            })
            foreign = handle(self.order_event(first_reference, second_order.order_id))
            missing = handle(self.order_event(first_reference, "synthetic-missing-order"))
            self.assertEqual(foreign, missing)
            self.assert_json_response(missing, 404, {
                "error": {"code": "ORDER_NOT_FOUND", "message": "Order not found."},
            })

            invalid_request = {"body": "synthetic-invalid-body", "rawQueryString": "unexpected=1"}
            unknown_event = self.order_event("synthetic-unknown-reference", first_order.order_id)
            unknown = handle(unknown_event)
            self.assertEqual(handle({**unknown_event, **invalid_request}), unknown)
            self.assert_json_response(unknown, 401, {
                "error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."},
            })
            self.assertEqual(unknown["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
            bad_request = handle({**self.order_event(first_reference, first_order.order_id), **invalid_request})
            self.assert_json_response(bad_request, 400, {
                "error": {"code": "INVALID_REQUEST", "message": "Invalid request."},
            })
            list_response = handle({**self.get_event(first_reference), "rawPath": "/api/orders"})
            self.assert_json_response(list_response, 404, {
                "error": {"code": "NOT_FOUND", "message": "Not found."},
            })

            self.clock.instant += timedelta(hours=2)
            expired = handle(self.order_event(first_reference, first_order.order_id))
            self.assertEqual(expired, unknown)
            self.assertEqual(handle({**self.order_event(first_reference, first_order.order_id),
                                     **invalid_request}), unknown)
        for response in (current, success, foreign, missing, unknown, bad_request, list_response, expired):
            for private in (first_reference, second_reference, first_session.session_id, first_session.customer_id,
                            second_session.session_id, second_session.customer_id, "SESSION#", "CUSTOMER#"):
                self.assertNotIn(private, json.dumps(response))
        log.assert_not_called()
        output.assert_not_called()
