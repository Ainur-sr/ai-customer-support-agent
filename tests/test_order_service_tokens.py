"""Offline coverage for service-level opaque order page continuations."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call, patch

from backend.domain.order import Order
from backend.domain.session import Session
from backend.order_page_token_store import InMemoryOrderPageTokenStore, InvalidOrderPageTokenError
from backend.order_repository import InMemoryOrderRepository, OrderPage, OrderRepository
from backend.order_service import OrderService, TokenizedOrderPage
from backend.session_repository import InMemorySessionRepository, SessionRepository
from backend.session_service import InvalidSessionError, SessionRepositoryError, SessionValidationService


class FakeClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestOrderServiceTokens(unittest.TestCase):
    def setUp(self) -> None:
        self.reference = "synthetic-bearer-reference"
        self.now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        self.expiration = self.now + timedelta(hours=1)
        self.clock = FakeClock(self.now)
        self.sessions_repository = InMemorySessionRepository({
            self.reference: Session("synthetic-session-a", "synthetic-customer-a", self.expiration),
            "other-session-reference": Session("synthetic-session-b", "synthetic-customer-a", self.expiration),
            "other-customer-reference": Session("synthetic-session-a", "synthetic-customer-b", self.expiration),
        })
        self.sessions = SessionValidationService(self.sessions_repository, self.clock)
        self.orders = [Order("synthetic-session-a", "synthetic-customer-a", f"synthetic-order-{n}",
                             "Synthetic headphones") for n in range(3)]
        self.repository = InMemoryOrderRepository(self.orders + [
            Order("synthetic-session-b", "synthetic-customer-a", "foreign-session", "Synthetic item"),
            Order("synthetic-session-a", "synthetic-customer-b", "foreign-customer", "Synthetic item"),
        ])
        self.store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=10), 5)
        self.service = OrderService(self.sessions, self.repository, self.store)
        self.token_a, self.token_b = "a" * 43, "b" * 43

    def test_multiple_pages_retry_and_final_page_without_issuing(self) -> None:
        sessions = Mock(spec=SessionValidationService, wraps=self.sessions)
        service = OrderService(sessions, self.repository, self.store)
        with patch("backend.order_page_token_store.secrets.token_urlsafe",
                   side_effect=[self.token_a, self.token_b, "c" * 43]) as generator:
            first = service.read_order_page_with_token(self.reference, 1)
            self.assertEqual(first.orders, [self.orders[0]])
            self.assertEqual(first.next_page_token, self.token_a)
            self.assertNotIn(self.token_a, repr(first))
            for secret in (self.reference, "synthetic-session-a", "synthetic-customer-a", "synthetic-order-0"):
                self.assertNotIn(secret, first.next_page_token)
            second = service.read_order_page_with_token(self.reference, 1, first.next_page_token)
            self.assertEqual(second, TokenizedOrderPage([self.orders[1]], self.token_b))
            self.assertEqual(service.read_order_page_with_token(self.reference, 1, first.next_page_token).orders,
                             [self.orders[1]])
            last = service.read_order_page_with_token(self.reference, 1, second.next_page_token)
        self.assertEqual(last, TokenizedOrderPage([self.orders[2]], None))
        self.assertIsNone(last.next_page_token)
        self.assertEqual(generator.call_count, 3)
        self.assertEqual(sessions.validate.call_args_list, [call(self.reference)] * 4)

    def test_validated_scope_expiration_and_order_of_calls(self) -> None:
        events = []
        sessions = Mock(spec=SessionValidationService, wraps=self.sessions)
        sessions.validate.side_effect = lambda reference: (events.append("validate"),
                                                           self.sessions.validate(reference))[1]
        repository = Mock(spec=OrderRepository)
        repository.read_order_page.side_effect = lambda *args: (events.append("read"),
                                                                 OrderPage(self.orders[:1], self.orders[0].order_id))[1]
        store = Mock(spec=InMemoryOrderPageTokenStore)
        store.resolve.side_effect = lambda *args: (events.append("resolve"), "previous-order")[1]
        store.issue.side_effect = lambda *args: (events.append("issue"), self.token_a)[1]
        service = OrderService(sessions, repository, store)
        result = service.read_order_page_with_token(self.reference, 2, self.token_b)
        self.assertEqual(events, ["validate", "resolve", "read", "issue"])
        self.assertEqual(result.orders, self.orders[:1])
        self.assertEqual(result.next_page_token, self.token_a)
        self.assertNotIn(self.token_a, repr(result))
        sessions.validate.assert_called_once_with(self.reference)
        store.resolve.assert_called_once_with(self.token_b, "synthetic-session-a", "synthetic-customer-a", 2)
        repository.read_order_page.assert_called_once_with("synthetic-session-a", "synthetic-customer-a", 2,
                                                          "previous-order")
        store.issue.assert_called_once_with("synthetic-session-a", "synthetic-customer-a",
                                            self.orders[0].order_id, 2, self.expiration)

    def test_session_fails_before_arguments_token_store_or_orders(self) -> None:
        store = Mock(spec=InMemoryOrderPageTokenStore)
        repository = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, repository, store)
        for reference in ("unknown-reference", self.reference):
            if reference == self.reference:
                self.clock.instant = self.expiration
            for limit, token in ((0, "malformed"), (1, self.token_a), (True, None)):
                with self.subTest(reference=reference, limit=limit, token=token):
                    with self.assertRaises(InvalidSessionError):
                        service.read_order_page_with_token(reference, limit, token)
        store.resolve.assert_not_called()
        store.issue.assert_not_called()
        repository.read_order_page.assert_not_called()

    def test_invalid_tokens_never_read_orders(self) -> None:
        repository = Mock(spec=OrderRepository)
        service = OrderService(self.sessions, repository, self.store)
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=self.token_a):
            first = self.service.read_order_page_with_token(self.reference, 1)
        self.assertEqual(first.next_page_token, self.token_a)
        for reference, limit, token in (
            (self.reference, 1, "z" * 43), (self.reference, 1, "bad!"),
            ("other-session-reference", 1, self.token_a),
            ("other-customer-reference", 1, self.token_a), (self.reference, 2, self.token_a),
        ):
            with self.subTest(reference=reference, limit=limit, token=token):
                with self.assertRaises(InvalidOrderPageTokenError):
                    service.read_order_page_with_token(reference, limit, token)
        self.clock.instant += timedelta(minutes=10)
        with self.assertRaises(InvalidOrderPageTokenError):
            service.read_order_page_with_token(self.reference, 1, self.token_a)
        repository.read_order_page.assert_not_called()

    def test_invalid_limit_and_missing_store_do_not_read_orders(self) -> None:
        repository = Mock(spec=OrderRepository)
        store = Mock(spec=InMemoryOrderPageTokenStore)
        service = OrderService(self.sessions, repository, store)
        for limit in (0, 51, True, "1"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                service.read_order_page_with_token(self.reference, limit, self.token_a)
        store.resolve.assert_not_called()
        repository.read_order_page.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "not configured"):
            OrderService(self.sessions, repository).read_order_page_with_token(self.reference, 1)
        repository.read_order_page.assert_not_called()

    def test_failures_propagate_without_partial_results(self) -> None:
        repository = Mock(spec=OrderRepository)
        store = Mock(spec=InMemoryOrderPageTokenStore)
        service = OrderService(self.sessions, repository, store)
        token_failure = RuntimeError("token resolution failed")
        store.resolve.side_effect = token_failure
        with self.assertRaises(RuntimeError) as caught:
            service.read_order_page_with_token(self.reference, 1, self.token_a)
        self.assertIs(caught.exception, token_failure)
        repository.read_order_page.assert_not_called()
        store.resolve.side_effect = None
        order_failure = RuntimeError("order page read failed")
        repository.read_order_page.side_effect = order_failure
        with self.assertRaises(RuntimeError) as caught:
            service.read_order_page_with_token(self.reference, 1)
        self.assertIs(caught.exception, order_failure)
        store.issue.assert_not_called()
        repository.read_order_page.side_effect = None
        repository.read_order_page.return_value = OrderPage(self.orders[:1], self.orders[0].order_id)
        issue_failure = RuntimeError("token store full")
        store.issue.side_effect = issue_failure
        with self.assertRaises(RuntimeError) as caught:
            service.read_order_page_with_token(self.reference, 1)
        self.assertIs(caught.exception, issue_failure)

    def test_full_real_store_fails_when_continuation_is_required(self) -> None:
        store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=10), 1)
        service = OrderService(self.sessions, self.repository, store)
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=self.token_a):
            service.read_order_page_with_token(self.reference, 1)
        with self.assertRaisesRegex(RuntimeError, "full"):
            service.read_order_page_with_token(self.reference, 1)
        self.assertEqual(store.resolve(self.token_a, "synthetic-session-a", "synthetic-customer-a", 1),
                         self.orders[0].order_id)

    def test_invalid_pages_never_issue_tokens(self) -> None:
        repository = Mock(spec=OrderRepository)
        store = Mock(spec=InMemoryOrderPageTokenStore)
        service = OrderService(self.sessions, repository, store)
        scope = ("synthetic-session-a", "synthetic-customer-a")
        cursor = self.orders[0].order_id
        invalid_pages = (
            OrderPage([Order(*scope, "bad id", "Synthetic")], cursor),
            OrderPage([Order(*scope, cursor, "")], cursor),
            OrderPage([Order(*scope, cursor, "Synthetic", "invalid")], cursor),
            OrderPage([Order(*scope, cursor, "Synthetic", datetime(2027, 1, 1))], cursor),
            OrderPage(self.orders[:2], cursor),
            OrderPage("not a list", cursor),
            OrderPage([self.orders[0]], ""),
            OrderPage([self.orders[0]], 42),
            OrderPage([Order("foreign-session", scope[1], cursor, "Synthetic")], cursor),
            OrderPage([Order(scope[0], "foreign-customer", cursor, "Synthetic")], cursor),
            OrderPage([None], cursor),
            None,
        )
        for page in invalid_pages:
            with self.subTest(page=page):
                repository.read_order_page.return_value = page
                with self.assertRaises((ValueError, TypeError)):
                    service.read_order_page_with_token(self.reference, 1)
                store.issue.assert_not_called()
        self.assertEqual(repository.read_order_page.call_count, len(invalid_pages))

    def test_existing_methods_and_session_lookup_failure(self) -> None:
        self.assertIs(OrderService(self.sessions, self.repository).get_order(self.reference,
                       self.orders[0].order_id), self.orders[0])
        self.assertEqual(self.service.list_orders(self.reference), self.orders)
        self.assertEqual(self.service.read_order_page(self.reference, 1), OrderPage(self.orders[:1],
                                                                                   self.orders[0].order_id))
        session_repository = Mock(spec=SessionRepository)
        session_repository.get_session.side_effect = RuntimeError("session lookup failed")
        repository = Mock(spec=OrderRepository)
        store = Mock(spec=InMemoryOrderPageTokenStore)
        broken = OrderService(SessionValidationService(session_repository, self.clock), repository, store)
        with self.assertRaises(SessionRepositoryError):
            broken.read_order_page_with_token(self.reference, 1, self.token_a)
        repository.read_order_page.assert_not_called()
        store.resolve.assert_not_called()