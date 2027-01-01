"""Offline tests for the standalone, session-scoped order-read adapter."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from backend.domain.order import Order
from backend.domain.session import Session
from backend.http_order import handle_order_request
from backend.order_repository import InMemoryOrderRepository, OrderRepository
from backend.order_service import OrderService
from backend.session_repository import InMemorySessionRepository, SessionRepository
from backend.session_service import SessionValidationService


class FixedClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestHttpOrder(unittest.TestCase):
    def setUp(self) -> None:
        self.reference = "synthetic-reference-only-for-tests"
        self.expires_at = datetime(2028, 1, 1, tzinfo=timezone.utc)
        self.clock = FixedClock(self.expires_at - timedelta(seconds=1))
        self.session = Session("internal-session-id", "internal-customer-id", self.expires_at)
        self.sessions = SessionValidationService(
            InMemorySessionRepository({self.reference: self.session}), self.clock,
        )
        self.orders = InMemoryOrderRepository([
            Order(self.session.session_id, self.session.customer_id, "known-order", "Synthetic headphones",
                  datetime(2027, 2, 1, 16, tzinfo=timezone(timedelta(hours=2)))),
            Order(self.session.session_id, self.session.customer_id, "unknown-eta", "Synthetic cable"),
            Order("foreign-session-id", self.session.customer_id, "foreign-order", "Private synthetic item"),
            Order(self.session.session_id, "foreign-customer-id", "foreign-customer", "Private synthetic item"),
        ])
        self.service = OrderService(self.sessions, self.orders)

    def event(self, order_id: str = "known-order", **changes: object) -> dict:
        event = {"requestContext": {"http": {"method": "GET"}},
                 "rawPath": f"/api/orders/{order_id}",
                 "rawQueryString": "", "headers": {"X-Demo-Session": self.reference}}
        event.update(changes)
        return event

    def response(self, event: dict, service: OrderService | None = None) -> dict:
        return handle_order_request(event, service or self.service)

    def check(self, response: dict, status: int, body: dict) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(json.loads(response["body"]), body)
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        for secret in (self.reference, "internal-session-id", "internal-customer-id",
                       "foreign-session-id", "foreign-customer-id", "SESSION#", "CUSTOMER#", "PK", "SK"):
            self.assertNotIn(secret, json.dumps(response))

    def test_accessible_order_returns_only_public_fields_and_utc_eta(self) -> None:
        response = self.response(self.event(session_id="ignored", customer_id="ignored"))
        self.check(response, 200, {"orderId": "known-order", "product": "Synthetic headphones",
                                   "deliveryEstimate": "2027-02-01T14:00:00Z"})
        self.assertEqual(set(json.loads(response["body"])), {"orderId", "product", "deliveryEstimate"})

    def test_missing_eta_is_null_and_still_200(self) -> None:
        self.check(self.response(self.event("unknown-eta")), 200,
                   {"orderId": "unknown-eta", "product": "Synthetic cable", "deliveryEstimate": None})

    def test_foreign_session_customer_and_missing_order_are_indistinguishable(self) -> None:
        missing = self.response(self.event("absent-order"))
        for order_id in ("foreign-order", "foreign-customer"):
            with self.subTest(order_id=order_id):
                self.assertEqual(self.response(self.event(order_id)), missing)
        self.check(missing, 404, {"error": {"code": "ORDER_NOT_FOUND", "message": "Order not found."}})

    def test_header_case_insensitive_and_malformed_references(self) -> None:
        success = self.response(self.event())
        for name in ("x-demo-session", "X-DEMO-SESSION", "x-DeMo-SeSsIoN"):
            with self.subTest(name=name):
                self.assertEqual(self.response(self.event(headers={name: self.reference})), success)
        bad = ({}, {"X-Demo-Session": ""}, {"X-Demo-Session": "a b"},
               {"X-Demo-Session": "a,b"}, {"X-Demo-Session": 42},
               {"X-Demo-Session": self.reference, "x-demo-session": self.reference})
        service = Mock(spec=OrderService)
        for headers in bad:
            with self.subTest(headers=headers):
                response = self.response(self.event(headers=headers), service=service)
                self.check(response, 401, {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}})
                self.assertEqual(response["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        service.get_order.assert_not_called()

    def test_unknown_and_expired_session_are_identical_and_do_not_read_orders(self) -> None:
        orders = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, orders)
        unknown = self.response(self.event(headers={"X-Demo-Session": "unknown-reference"}), service)
        self.clock.instant = self.expires_at
        expired = self.response(self.event(), service)
        self.assertEqual(unknown, expired)
        self.check(expired, 401, {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}})
        self.assertEqual(expired["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        orders.get_order.assert_not_called()

    def test_order_and_session_repository_failures_are_generic_503_without_logging(self) -> None:
        orders = Mock(spec=OrderRepository)
        orders.get_order.side_effect = RuntimeError("private database key SESSION# and synthetic-reference-only-for-tests")
        session_repository = Mock(spec=SessionRepository)
        session_repository.get_session.side_effect = RuntimeError("private session failure")
        broken_sessions = SessionValidationService(session_repository, self.clock)
        with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
            for service in (OrderService(self.sessions, orders), OrderService(broken_sessions, orders)):
                response = self.response(self.event(), service)
                self.check(response, 503, {"error": {"code": "SERVICE_UNAVAILABLE",
                                                    "message": "Service temporarily unavailable."}})
        log.assert_not_called()
        output.assert_not_called()

    def test_invalid_stored_order_or_session_data_is_503(self) -> None:
        orders = Mock(spec=OrderRepository)
        for order in (Order(self.session.session_id, self.session.customer_id, "known-order", "Synthetic", "invalid"),
                      Order(self.session.session_id, self.session.customer_id, "known-order", "Synthetic",
                            datetime(2027, 2, 1)),
                      Order(self.session.session_id, self.session.customer_id, "other-order", "Synthetic"),
                      Order(self.session.session_id, self.session.customer_id, "known-order", None)):
            with self.subTest(order=order):
                orders.get_order.return_value = order
                self.check(self.response(self.event(), OrderService(self.sessions, orders)), 503,
                           {"error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."}})
        broken = SessionValidationService(InMemorySessionRepository({self.reference: Session(
            self.session.session_id, self.session.customer_id, datetime(2028, 1, 1),
        )}), self.clock)
        self.check(self.response(self.event(), OrderService(broken, self.orders)), 503,
                   {"error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."}})

    def test_invalid_order_ids_and_unsupported_routes(self) -> None:
        for order_id in ("", "a" * 129, "a.b", "a/b", "%61", "é", "a b"):
            with self.subTest(order_id=order_id):
                self.check(self.response(self.event(order_id)), 400,
                           {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}})
        for order_id in ("a", "Z_9-", "a" * 128):
            with self.subTest(order_id=order_id):
                self.check(self.response(self.event(order_id)), 404,
                           {"error": {"code": "ORDER_NOT_FOUND", "message": "Order not found."}})
        for changes in ({"rawPath": "/api/orders"}, {"rawPath": "/api/session"},
                        {"requestContext": {"http": {"method": "POST"}}}):
            with self.subTest(changes=changes):
                self.check(self.response(self.event(**changes)), 404,
                           {"error": {"code": "NOT_FOUND", "message": "Not found."}})

    def test_unexpected_queries_and_nonempty_or_malformed_bodies(self) -> None:
        invalid = ({"rawQueryString": "unexpected=1"}, {"queryStringParameters": {"unexpected": "1"}},
                   {"body": "private-body"}, {"body": " \n"}, {"body": 42},
                   {"body": {"private": "body"}},
                   {"body": "cHJpdmF0ZS1ib2R5", "isBase64Encoded": True})
        for changes in invalid:
            with self.subTest(changes=changes):
                self.check(self.response(self.event(**changes)), 400,
                           {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}})
        for changes in ({}, {"body": None}, {"body": ""}):
            with self.subTest(changes=changes):
                self.assertEqual(self.response(self.event(**changes))["statusCode"], 200)

    def test_valid_session_with_invalid_body_or_query_never_reads_order_repository(self) -> None:
        orders = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, orders)
        for changes in ({"body": "private-body"}, {"rawQueryString": "unexpected=1"},
                        {"queryStringParameters": {"unexpected": "1"}}):
            with self.subTest(changes=changes):
                self.check(self.response(self.event(**changes), service), 400,
                           {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}})
        orders.get_order.assert_not_called()
        orders.list_orders.assert_not_called()

    def test_authentication_precedes_invalid_query_and_body_without_order_lookup(self) -> None:
        orders = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, orders)
        unknown_event = self.event(headers={"X-Demo-Session": "unknown-reference"})
        baseline = self.response(unknown_event, service)
        for changes in ({"body": "private-body"}, {"rawQueryString": "unexpected=1"},
                        {"body": 42, "queryStringParameters": {"unexpected": "1"}}):
            with self.subTest(changes=changes):
                self.assertEqual(self.response({**unknown_event, **changes}, service), baseline)
                self.clock.instant = self.expires_at
                self.assertEqual(self.response(self.event(**changes), service), baseline)
                self.clock.instant = self.expires_at - timedelta(seconds=1)
        self.check(baseline, 401, {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}})
        orders.get_order.assert_not_called()

    def test_session_repository_failure_on_invalid_request_is_generic_503(self) -> None:
        repository = Mock(spec=SessionRepository)
        repository.get_session.side_effect = RuntimeError("private session failure")
        orders = Mock(spec=OrderRepository)
        service = OrderService(SessionValidationService(repository, self.clock), orders)
        for changes in ({"body": "private-body"}, {"rawQueryString": "unexpected=1"}):
            with self.subTest(changes=changes):
                self.check(self.response(self.event(**changes), service), 503,
                           {"error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."}})
        orders.get_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
