"""Offline tests for the standalone local orders-list adapter."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from backend.domain.order import Order
from backend.domain.session import Session
from backend.http_order_list import handle_order_list_request
from backend.order_page_token_store import InMemoryOrderPageTokenStore
from backend.order_repository import InMemoryOrderRepository, OrderPage, OrderRepository
from backend.order_service import OrderService, TokenizedOrderPage
from backend.session_repository import InMemorySessionRepository, SessionRepository
from backend.session_service import SessionValidationService


class Clock:
    def __init__(self, now: datetime) -> None:
        self.instant = now

    def now(self) -> datetime:
        return self.instant


class TestHttpOrderList(unittest.TestCase):
    def setUp(self) -> None:
        self.reference = "synthetic-reference-secret"
        self.expires_at = datetime(2028, 1, 1, tzinfo=timezone.utc)
        self.clock = Clock(self.expires_at - timedelta(hours=1))
        self.session = Session("internal-session-id", "internal-customer-id", self.expires_at)
        self.sessions = SessionValidationService(InMemorySessionRepository({
            self.reference: self.session,
            "other-session-ref": Session("other-session-id", "internal-customer-id", self.expires_at),
            "other-customer-ref": Session("internal-session-id", "other-customer-id", self.expires_at),
        }), self.clock)
        self.orders = [
            Order(self.session.session_id, self.session.customer_id, "synthetic-order-1", "Synthetic headphones",
                  datetime(2027, 2, 3, 14, tzinfo=timezone(timedelta(hours=2)))),
            Order(self.session.session_id, self.session.customer_id, "synthetic-order-2", "Synthetic cable"),
            Order(self.session.session_id, self.session.customer_id, "synthetic-order-3", "Synthetic case"),
        ]
        self.repository = InMemoryOrderRepository(self.orders + [
            Order("other-session-id", self.session.customer_id, "foreign-session", "Private item"),
            Order(self.session.session_id, "other-customer-id", "foreign-customer", "Private item"),
        ])
        self.store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=10), 10)
        self.service = OrderService(self.sessions, self.repository, self.store)
        self.token_a, self.token_b = "a" * 43, "b" * 43

    def event(self, raw: str = "", **changes: object) -> dict:
        event = {"requestContext": {"http": {"method": "GET"}}, "rawPath": "/api/orders",
                 "rawQueryString": raw, "headers": {"X-Demo-Session": self.reference}}
        event.update(changes)
        return event

    def response(self, event: dict, service: OrderService | None = None) -> dict:
        return handle_order_list_request(event, service if service is not None else self.service)

    def check(self, response: dict, status: int, payload: dict) -> None:
        self.assertEqual(response["statusCode"], status)
        self.assertEqual(json.loads(response["body"]), payload)
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        for secret in (self.reference, "internal-session-id", "internal-customer-id", "other-session-id",
                       "other-customer-id", "SESSION#", "CUSTOMER#", "private database error"):
            self.assertNotIn(secret, json.dumps(response))

    def error(self, status: int) -> dict:
        code, message = {400: ("INVALID_REQUEST", "Invalid request."),
                         401: ("SESSION_UNAVAILABLE", "Session unavailable."),
                         503: ("SERVICE_UNAVAILABLE", "Service temporarily unavailable."),
                         404: ("NOT_FOUND", "Not found.")}[status]
        return {"error": {"code": code, "message": message}}

    def test_first_middle_final_retry_and_exact_fields(self) -> None:
        with patch("backend.order_page_token_store.secrets.token_urlsafe",
                   side_effect=[self.token_a, self.token_b, "c" * 43]):
            first = self.response(self.event("limit=1", queryStringParameters={"limit": "1"}))
            first_body = json.loads(first["body"])
            self.check(first, 200, {"orders": [{"orderId": "synthetic-order-1", "product": "Synthetic headphones",
                                               "deliveryEstimate": "2027-02-03T12:00:00Z"}],
                                    "nextPageToken": self.token_a})
            self.assertEqual(set(first_body["orders"][0]), {"orderId", "product", "deliveryEstimate"})
            self.assertNotEqual(first_body["nextPageToken"], self.orders[0].order_id)
            middle = self.response(self.event("limit=1&pageToken=" + self.token_a))
            self.check(middle, 200, {"orders": [{"orderId": "synthetic-order-2", "product": "Synthetic cable",
                                                "deliveryEstimate": None}], "nextPageToken": self.token_b})
            last = self.response(self.event("limit=1&pageToken=" + self.token_b))
            self.check(last, 200, {"orders": [{"orderId": "synthetic-order-3", "product": "Synthetic case",
                                              "deliveryEstimate": None}], "nextPageToken": None})
            retry = self.response(self.event("limit=1&pageToken=" + self.token_a))
            self.assertEqual(json.loads(retry["body"])["orders"], json.loads(middle["body"])["orders"])

    def test_default_boundaries_and_empty_page(self) -> None:
        for raw in ("", "limit=20", "limit=50", "limit=050"):
            with self.subTest(raw=raw):
                result = self.response(self.event(raw, body=""))
                self.assertEqual(result["statusCode"], 200)
                self.assertEqual([o["orderId"] for o in json.loads(result["body"])["orders"]],
                                 [order.order_id for order in self.orders])
                self.assertIsNone(json.loads(result["body"])["nextPageToken"])
        empty = OrderService(self.sessions, InMemoryOrderRepository(), self.store)
        self.check(self.response(self.event(body=None), empty), 200, {"orders": [], "nextPageToken": None})
        for name in ("x-demo-session", "X-DEMO-SESSION"):
            self.assertEqual(self.response(self.event(headers={name: self.reference}))["statusCode"], 200)

    def test_valid_page_validates_once_and_invalid_request_validates_before_400(self) -> None:
        sessions = Mock(spec=SessionValidationService, wraps=self.sessions)
        service = OrderService(sessions, self.repository, self.store)
        self.assertEqual(self.response(self.event(), service)["statusCode"], 200)
        sessions.validate.assert_called_once_with(self.reference)
        sessions.validate.reset_mock()
        self.check(self.response(self.event("limit=0", body="private"), service), 400, self.error(400))
        sessions.validate.assert_called_once_with(self.reference)

    def test_invalid_queries_bodies_and_no_order_reads(self) -> None:
        repository = Mock(spec=OrderRepository)
        store = Mock(spec=InMemoryOrderPageTokenStore)
        service = OrderService(self.sessions, repository, store)
        invalid = [
            "limit=", "pageToken=", "limit=1&limit=2", "pageToken=x&pageToken=y",
            "limit=1&unexpected=x", "unknown=x", "limit", "=1", "&limit=1", "limit=1&",
            "limit=%", "limit=%G1", "limit=%FF", "limit=%C3%28", "limit=1%00",
            "limit=+1", "limit=%2B1", "limit=\u00e9", "limit=0", "limit=51", "limit=-1",
            "limit=1.0", "limit=\u0661", "limit=1&limit=1", "limit=1&pageToken=x&limit=2",
            "pageToken=" + "x" * 4096,
        ]
        for raw in invalid:
            with self.subTest(raw=raw[:50]):
                self.check(self.response(self.event(raw), service), 400, self.error(400))
        for changes in (
            {"rawQueryString": None}, {"rawQueryString": 42},
            {"rawQueryString": "limit=1", "queryStringParameters": None, "body": "private body"},
            {"queryStringParameters": {"limit": "1"}},
            {"rawQueryString": "limit=1", "queryStringParameters": {}},
            {"rawQueryString": "limit=1", "queryStringParameters": {"limit": "2"}},
            {"rawQueryString": "limit=1", "queryStringParameters": {"limit": 1}},
            {"rawQueryString": "limit=1", "queryStringParameters": "limit=1"},
            {"body": "private body"}, {"body": " "}, {"body": 42}, {"body": {"secret": "body"}},
            {"body": "cHJpdmF0ZQ==", "isBase64Encoded": True},
        ):
            with self.subTest(changes=changes):
                self.check(self.response(self.event(**changes), service), 400, self.error(400))
        repository.read_order_page.assert_not_called()
        store.resolve.assert_not_called()
        store.issue.assert_not_called()

    def test_authentication_priority_and_identical_unknown_expired(self) -> None:
        repository = Mock(spec=OrderRepository)
        store = Mock(spec=InMemoryOrderPageTokenStore)
        service = OrderService(self.sessions, repository, store)
        unknown = self.response(self.event(headers={"X-Demo-Session": "unknown-reference"}), service)
        self.check(unknown, 401, self.error(401))
        self.assertEqual(unknown["headers"]["WWW-Authenticate"], 'DemoSession realm="demo"')
        for headers in ({}, {"X-Demo-Session": ""}, {"X-Demo-Session": "with space"},
                        {"X-Demo-Session": "a,b"}, {"X-Demo-Session": 1},
                        {"X-Demo-Session": "a" * 129},
                        {"X-Demo-Session": self.reference, "x-demo-session": self.reference}):
            with self.subTest(headers=headers):
                self.assertEqual(self.response(self.event(headers=headers, rawQueryString="bad=%"), service), unknown)
        for changes in ({"rawQueryString": "bad=%"}, {"rawQueryString": 42, "body": 42},
                        {"body": "private body"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.response(self.event(headers={"X-Demo-Session": "unknown-reference"},
                                                          **changes), service), unknown)
                self.clock.instant = self.expires_at
                self.assertEqual(self.response(self.event(**changes), service), unknown)
                self.clock.instant -= timedelta(hours=1)
        self.clock.instant = self.expires_at
        self.assertEqual(self.response(self.event(), service), unknown)
        repository.read_order_page.assert_not_called()
        store.resolve.assert_not_called()
        store.issue.assert_not_called()

    def test_invalid_tokens_rejected_before_order_read(self) -> None:
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=self.token_a):
            self.assertEqual(json.loads(self.response(self.event("limit=1"))["body"])["nextPageToken"],
                             self.token_a)
        repository = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, repository, self.store)
        for reference, limit, token in (
            (self.reference, 1, "z" * 43), (self.reference, 1, "bad"),
            ("other-session-ref", 1, self.token_a), ("other-customer-ref", 1, self.token_a),
            (self.reference, 2, self.token_a),
        ):
            with self.subTest(reference=reference, limit=limit, token=token):
                result = self.response(self.event(f"limit={limit}&pageToken={token}",
                                                  headers={"X-Demo-Session": reference}), service)
                self.check(result, 400, self.error(400))
        self.clock.instant += timedelta(minutes=10)
        self.check(self.response(self.event("limit=1&pageToken=" + self.token_a), service), 400, self.error(400))
        repository.read_order_page.assert_not_called()

    def test_dependency_and_stored_data_failures_are_generic_503(self) -> None:
        repository = Mock(spec=OrderRepository)
        store = Mock(spec=InMemoryOrderPageTokenStore)
        service = OrderService(self.sessions, repository, store)
        repository.read_order_page.side_effect = ValueError("private database error SESSION#")
        self.check(self.response(self.event(), service), 503, self.error(503))
        repository.read_order_page.side_effect = None
        repository.read_order_page.return_value = OrderPage(self.orders[:1], self.orders[0].order_id)
        store.issue.side_effect = RuntimeError("private token store full")
        self.check(self.response(self.event("limit=1"), service), 503, self.error(503))
        store.issue.side_effect = None
        store.resolve.side_effect = ValueError("private database error")
        self.check(self.response(self.event("pageToken=" + self.token_a), service), 503, self.error(503))
        store.resolve.side_effect = None
        for invalid in (
            Order(self.session.session_id, self.session.customer_id, "bad order", "Synthetic"),
            Order(self.session.session_id, self.session.customer_id, "valid", ""),
            Order(self.session.session_id, self.session.customer_id, "valid", "Synthetic", "bad eta"),
            Order(self.session.session_id, self.session.customer_id, "valid", "Synthetic", datetime(2027, 2, 3)),
            Order("other-session-id", self.session.customer_id, "valid", "Private item"),
            Order(self.session.session_id, "other-customer-id", "valid", "Private item"),
            None,
        ):
            with self.subTest(invalid=invalid):
                repository.read_order_page.return_value = OrderPage([self.orders[0], invalid], None)
                self.check(self.response(self.event(), service), 503, self.error(503))
        for invalid_page in (None, OrderPage("not a list", None),
                             TokenizedOrderPage(self.orders, "not-a-token"),
                             TokenizedOrderPage(self.orders, None)):
            with self.subTest(invalid_page=invalid_page):
                fake = Mock(spec=OrderService)
                fake.read_order_page_with_token.return_value = invalid_page
                self.check(self.response(self.event("limit=1"), fake), 503, self.error(503))
        session_repository = Mock(spec=SessionRepository)
        session_repository.get_session.side_effect = RuntimeError("private database error")
        broken = OrderService(SessionValidationService(session_repository, self.clock), repository, store)
        self.check(self.response(self.event(body="private"), broken), 503, self.error(503))

    def test_full_local_token_store_and_unexpected_service_failure(self) -> None:
        store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=10), 1)
        service = OrderService(self.sessions, self.repository, store)
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=self.token_a):
            self.assertEqual(self.response(self.event("limit=1"), service)["statusCode"], 200)
        self.check(self.response(self.event("limit=1"), service), 503, self.error(503))
        fake = Mock(spec=OrderService)
        fake.read_order_page_with_token.side_effect = ValueError("private database error")
        self.check(self.response(self.event(), fake), 503, self.error(503))

    def test_invalid_continuation_does_not_fill_store_before_retry(self) -> None:
        repository = Mock(spec=OrderRepository)
        store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=10), 1)
        service = OrderService(self.sessions, repository, store)
        repository.read_order_page.return_value = OrderPage(
            [Order(self.session.session_id, self.session.customer_id, "bad id", "Synthetic")], "bad id")
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=self.token_a) as generator:
            self.check(self.response(self.event("limit=1"), service), 503, self.error(503))
            generator.assert_not_called()
            self.assertEqual(len(store._entries), 0)
            repository.read_order_page.return_value = OrderPage(self.orders[:1], self.orders[0].order_id)
            self.check(self.response(self.event("limit=1"), service), 200,
                       {"orders": [{"orderId": "synthetic-order-1", "product": "Synthetic headphones",
                                    "deliveryEstimate": "2027-02-03T12:00:00Z"}],
                        "nextPageToken": self.token_a})
            generator.assert_called_once_with(32)
        self.assertEqual(len(store._entries), 1)

    def test_no_request_logging_or_exception_details(self) -> None:
        repository = Mock(spec=OrderRepository)
        repository.read_order_page.side_effect = RuntimeError("private database error")
        service = OrderService(self.sessions, repository, self.store)
        with patch("logging.Logger._log") as log, patch("builtins.print") as output:
            self.check(self.response(self.event("limit=1", body=""), service), 503, self.error(503))
            self.check(self.response(self.event("limit=1&unknown=private", body="secret")), 400,
                       self.error(400))
        log.assert_not_called()
        output.assert_not_called()

    def test_only_exact_route_is_supported(self) -> None:
        for changes in ({"rawPath": "/api/orders/"}, {"rawPath": "/api/orders/one"},
                        {"rawPath": "/api/session"}, {"requestContext": {"http": {"method": "POST"}}},
                        {"requestContext": None}):
            with self.subTest(changes=changes):
                self.check(self.response(self.event(**changes)), 404, self.error(404))


if __name__ == "__main__":
    unittest.main()