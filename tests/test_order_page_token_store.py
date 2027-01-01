"""Deterministic offline tests for the local orders-list token store."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.order_page_token_store import InMemoryOrderPageTokenStore, InvalidOrderPageTokenError


class FixedClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestOrderPageTokenStore(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        self.clock = FixedClock(self.now)
        self.store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=10), 2)
        self.session_expiration = self.now + timedelta(hours=1)
        self.reference = "synthetic-secret-session-reference"
        self.session_id = "synthetic-session-id"
        self.customer_id = "synthetic-customer-id"
        self.cursor = "synthetic-internal-order-id"
        self.token_a = "a" * 43
        self.token_b = "b" * 43

    def issue(self, token: str, store: InMemoryOrderPageTokenStore | None = None,
              expiration: datetime | None = None) -> str:
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=token) as generator:
            issued = (store or self.store).issue(
                self.session_id, self.customer_id, self.cursor, 2,
                expiration or self.session_expiration,
            )
        generator.assert_called_once_with(32)
        return issued

    def test_issue_resolve_retry_and_opaque_token(self) -> None:
        token = self.issue(self.token_a)
        self.assertEqual(token, self.token_a)
        for secret in (self.reference, self.session_id, self.customer_id, self.cursor):
            self.assertNotIn(secret, token)
            self.assertNotIn(secret, repr(self.store._entries))
        self.assertEqual(self.store.resolve(token, self.session_id, self.customer_id, 2), self.cursor)
        self.assertEqual(self.store.resolve(token, self.session_id, self.customer_id, 2), self.cursor)

    def test_rejects_wrong_scope_or_limit_without_consuming_token(self) -> None:
        token = self.issue(self.token_a)
        for session_id, customer_id, limit in (
            ("other-session", self.customer_id, 2),
            (self.session_id, "other-customer", 2),
            (self.session_id, self.customer_id, 3),
        ):
            with self.subTest(session_id=session_id, customer_id=customer_id, limit=limit):
                with self.assertRaises(InvalidOrderPageTokenError):
                    self.store.resolve(token, session_id, customer_id, limit)
        self.assertEqual(self.store.resolve(token, self.session_id, self.customer_id, 2), self.cursor)

    def test_unknown_malformed_and_expired_tokens(self) -> None:
        self.issue(self.token_a)
        for token in ("x" * 43, "", "a!", self.token_a + "=", None, 123):
            with self.subTest(token=token), self.assertRaises(InvalidOrderPageTokenError):
                self.store.resolve(token, self.session_id, self.customer_id, 2)
        self.clock.instant = self.now + timedelta(minutes=10)
        with self.assertRaises(InvalidOrderPageTokenError):
            self.store.resolve(self.token_a, self.session_id, self.customer_id, 2)
        self.assertNotIn(self.token_a, self.store._entries)

    def test_expiration_is_exclusive_and_capped_at_session_in_utc(self) -> None:
        session_end = (self.now + timedelta(minutes=3)).astimezone(timezone(timedelta(hours=5)))
        self.issue(self.token_a, expiration=session_end)
        self.assertEqual(self.store._entries[self.token_a].expires_at, self.now + timedelta(minutes=3))
        self.assertEqual(self.store._entries[self.token_a].expires_at.tzinfo, timezone.utc)
        self.clock.instant = (self.now + timedelta(minutes=3) - timedelta(microseconds=1)).astimezone(
            timezone(timedelta(hours=-4)))
        self.assertEqual(self.store.resolve(self.token_a, self.session_id, self.customer_id, 2), self.cursor)
        self.clock.instant = session_end
        with self.assertRaises(InvalidOrderPageTokenError):
            self.store.resolve(self.token_a, self.session_id, self.customer_id, 2)

    def test_capacity_does_not_evict_live_tokens_and_cleans_expired_entries(self) -> None:
        store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=1), 1)
        self.issue(self.token_a, store)
        with patch("backend.order_page_token_store.secrets.token_urlsafe") as generator:
            with self.assertRaisesRegex(RuntimeError, "full"):
                store.issue(self.session_id, self.customer_id, self.cursor, 2, self.session_expiration)
            generator.assert_not_called()
        self.assertEqual(store.resolve(self.token_a, self.session_id, self.customer_id, 2), self.cursor)
        self.clock.instant += timedelta(minutes=1)
        self.issue(self.token_b, store)
        self.assertNotIn(self.token_a, store._entries)
        self.assertEqual(store.resolve(self.token_b, self.session_id, self.customer_id, 2), self.cursor)

    def test_collisions_retry_and_fail_after_bounded_attempts(self) -> None:
        self.issue(self.token_a)
        with patch("backend.order_page_token_store.secrets.token_urlsafe",
                   side_effect=[self.token_a, self.token_b]) as generator:
            self.assertEqual(self.store.issue(
                self.session_id, self.customer_id, self.cursor, 2, self.session_expiration), self.token_b)
            self.assertEqual(generator.call_count, 2)
        store = InMemoryOrderPageTokenStore(self.clock, timedelta(minutes=10), 2)
        self.issue(self.token_a, store)
        with patch("backend.order_page_token_store.secrets.token_urlsafe", return_value=self.token_a) as generator:
            with self.assertRaisesRegex(RuntimeError, "allocate"):
                store.issue(self.session_id, self.customer_id, self.cursor, 2, self.session_expiration)
            self.assertEqual(generator.call_count, 5)
        self.assertEqual(len(store._entries), 1)

    def test_concurrent_issuance_respects_capacity(self) -> None:
        with patch("backend.order_page_token_store.secrets.token_urlsafe",
                   side_effect=[self.token_a, self.token_b]) as generator:
            def attempt(_index: int) -> str:
                try:
                    return self.store.issue(
                        self.session_id, self.customer_id, self.cursor, 2, self.session_expiration)
                except RuntimeError:
                    return "full"

            with ThreadPoolExecutor(max_workers=3) as pool:
                outcomes = list(pool.map(attempt, range(3)))
        self.assertCountEqual(outcomes, [self.token_a, self.token_b, "full"])
        self.assertEqual(generator.call_count, 2)
        self.assertEqual(len(self.store._entries), 2)

    def test_invalid_configuration_and_timestamps(self) -> None:
        for lifetime in (timedelta(0), timedelta(seconds=-1), None, 10):
            with self.subTest(lifetime=lifetime), self.assertRaises(ValueError):
                InMemoryOrderPageTokenStore(self.clock, lifetime, 1)
        for capacity in (0, -1, True, 1.5, None):
            with self.subTest(capacity=capacity), self.assertRaises(ValueError):
                InMemoryOrderPageTokenStore(self.clock, timedelta(seconds=1), capacity)
        for expiration in (None, "tomorrow", self.now.replace(tzinfo=None), self.now):
            with self.subTest(expiration=expiration), self.assertRaises(ValueError):
                self.store.issue(self.session_id, self.customer_id, self.cursor, 2, expiration)
        self.issue(self.token_a)
        self.clock.instant = self.now.replace(tzinfo=None)
        with self.assertRaises(ValueError):
            self.store.issue(self.session_id, self.customer_id, self.cursor, 2, self.session_expiration)
        with self.assertRaises(ValueError):
            self.store.resolve(self.token_a, self.session_id, self.customer_id, 2)
        self.clock.instant = "invalid"
        with self.assertRaises(ValueError):
            self.store.resolve(self.token_a, self.session_id, self.customer_id, 2)

    def test_invalid_page_arguments_and_scope(self) -> None:
        for cursor in (None, "", 23):
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                self.store.issue(self.session_id, self.customer_id, cursor, 2, self.session_expiration)
        for limit in (0, True, 51):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.store.issue(self.session_id, self.customer_id, self.cursor, limit, self.session_expiration)
        for scope in (("", self.customer_id), (self.session_id, None)):
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                self.store.issue(*scope, self.cursor, 2, self.session_expiration)