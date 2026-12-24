"""Offline tests for digest-scoped DynamoDB session lookups."""

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock

from backend.domain.session import Session
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.session_repository import SessionRepository


REFERENCE = "synthetic-session-reference-1"
DIGEST = "3ed9636190dc099f0e18bd6cf7182001812d6fd6d05c5e2a24b8ca30e7f2f03d"
PK = f"SESSION#{DIGEST}"


def session_item(expires_at: str = "2027-01-10T14:00:00+02:00") -> dict:
    """Build a synthetic session record without storing its raw reference."""
    return {
        "PK": PK,
        "SK": "META",
        "session_id": "demo-session-1",
        "customer_id": "demo-customer-1",
        "expires_at": expires_at,
    }


class TestDynamoDBSessionRepository(unittest.TestCase):
    def setUp(self) -> None:
        self.table = Mock()
        self.repository: SessionRepository = DynamoDBSessionRepository(self.table)

    def test_valid_session_preserves_expiration_timezone(self) -> None:
        self.table.get_item.return_value = {"Item": session_item()}

        result = self.repository.get_session(REFERENCE)

        self.assertEqual(result, Session(
            "demo-session-1", "demo-customer-1",
            datetime(2027, 1, 10, 14, tzinfo=timezone(timedelta(hours=2))),
        ))
        self.assertEqual(result.expires_at.utcoffset(), timedelta(hours=2))

    def test_missing_record_returns_none(self) -> None:
        self.table.get_item.return_value = {}

        self.assertIsNone(self.repository.get_session(REFERENCE))

    def test_exact_digest_lookup_key(self) -> None:
        self.table.get_item.return_value = {}

        self.repository.get_session(REFERENCE)

        self.table.get_item.assert_called_once_with(
            Key={"PK": PK, "SK": "META"}, ConsistentRead=True,
        )
        self.assertNotIn(REFERENCE, str(self.table.get_item.call_args))

    def test_malformed_expiration_is_rejected(self) -> None:
        for expiration in ("invalid", "2027-01-10T12:00:00", 123):
            with self.subTest(expiration=expiration):
                self.table.get_item.return_value = {"Item": session_item(expiration)}

                with self.assertRaisesRegex(ValueError, "Malformed session expiration") as error:
                    self.repository.get_session(REFERENCE)
                self.assertNotIn(REFERENCE, str(error.exception))

    def test_database_error_is_not_treated_as_missing(self) -> None:
        self.table.get_item.side_effect = RuntimeError("database unavailable")

        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            self.repository.get_session(REFERENCE)

    def test_malformed_identifiers_and_keys_are_rejected(self) -> None:
        for changes in ({"session_id": ""}, {"customer_id": None}, {"SK": "OTHER"}, {"PK": "SESSION#wrong"}):
            with self.subTest(changes=changes):
                self.table.get_item.return_value = {"Item": session_item() | changes}

                with self.assertRaisesRegex(ValueError, "Malformed session record"):
                    self.repository.get_session(REFERENCE)