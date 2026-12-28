"""Offline tests for process-local synthetic session creation."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock, patch
from uuid import UUID
from zoneinfo import ZoneInfo

from backend.domain.delivery_condition import DeliveryDecision, evaluate_delivery_delay
from backend.order_service import OrderService
from backend.session_creation import InMemorySessionCreationStorage, SessionCreationService
from backend.session_service import InvalidSessionError, SessionValidationService


class FixedClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestSessionCreation(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FixedClock(datetime(2027, 2, 1, 12, tzinfo=timezone.utc))
        self.lifetime = timedelta(hours=2)
        self.storage = InMemorySessionCreationStorage()
        self.creator = SessionCreationService(self.storage, self.clock, self.lifetime)
        self.validator = SessionValidationService(self.storage, self.clock)
        self.orders = OrderService(self.validator, self.storage)

    def test_created_session_validates_and_retrieves_both_orders(self) -> None:
        with (
            patch("backend.session_creation.generate_session_reference", return_value="synthetic-ref-a"),
            patch("backend.session_creation.uuid4", side_effect=[UUID(int=n) for n in range(1, 5)]),
        ):
            reference = self.creator.create_session()

        session = self.validator.validate(reference)
        self.assertEqual((session.session_id, session.customer_id),
                         ("demo-session-" + UUID(int=1).hex, "demo-customer-" + UUID(int=2).hex))
        listed = self.orders.list_orders(reference)
        self.assertEqual(len(listed), 2)
        self.assertEqual([order.order_id for order in listed], [
            "synthetic-headphones-a-" + UUID(int=3).hex,
            "synthetic-headphones-b-" + UUID(int=4).hex,
        ])
        self.assertEqual([order.product for order in listed], ["Synthetic headphones A", "Synthetic headphones B"])
        self.assertEqual([order.delivery_estimate for order in listed], [
            self.clock.instant + timedelta(hours=48),
            self.clock.instant + timedelta(hours=72),
        ])
        for order in listed:
            self.assertIsNotNone(order.delivery_estimate.tzinfo)
            self.assertEqual(self.storage.get_order(session.session_id, session.customer_id, order.order_id), order)
            self.assertEqual(self.orders.get_order(reference, order.order_id), order)
        self.assertEqual(evaluate_delivery_delay(self.clock.instant, listed[0].delivery_estimate, 48),
                         DeliveryDecision.NOT_MET)
        self.assertEqual(evaluate_delivery_delay(self.clock.instant, listed[1].delivery_estimate, 48),
                         DeliveryDecision.MET)

    def test_creation_reads_clock_once_for_expiration_and_both_estimates(self) -> None:
        clock = Mock()
        clock.now.return_value = self.clock.instant
        creator = SessionCreationService(self.storage, clock, self.lifetime)
        with patch("backend.session_creation.generate_session_reference", return_value="synthetic-ref-a"):
            reference = creator.create_session()
        clock.now.assert_called_once_with()
        self.assertEqual(self.storage.get_session(reference).expires_at, self.clock.instant + self.lifetime)
        self.assertEqual([order.delivery_estimate for order in self.storage.list_orders(
            self.storage.get_session(reference).session_id, self.storage.get_session(reference).customer_id,
        )], [self.clock.instant + timedelta(hours=48), self.clock.instant + timedelta(hours=72)])

    def test_creation_details_return_exact_stored_utc_expiration_after_one_write(self) -> None:
        instant = datetime(2026, 10, 24, 10, tzinfo=ZoneInfo("Europe/London"))
        clock = Mock()
        clock.now.return_value = instant
        storage = Mock()
        creator = SessionCreationService(storage, clock, timedelta(hours=50))
        reference = "synthetic-details-reference"

        with patch("backend.session_creation.generate_session_reference", return_value=reference):
            result = creator.create_session_details()

        clock.now.assert_called_once_with()
        storage.save_session.assert_called_once()
        saved_reference, session, orders = storage.save_session.call_args.args
        self.assertEqual(saved_reference, reference)
        self.assertEqual(result.reference, reference)
        self.assertIs(result.expires_at, session.expires_at)
        self.assertIs(result.expires_at.tzinfo, timezone.utc)
        self.assertEqual(result.expires_at, instant.astimezone(timezone.utc) + timedelta(hours=50))
        self.assertEqual(len(orders), 2)
        self.assertEqual([order.product for order in orders],
                         ["Synthetic headphones A", "Synthetic headphones B"])
        self.assertNotIn(reference, repr(result))
        with self.assertRaises(FrozenInstanceError):
            result.reference = "changed"

    def test_creation_details_do_not_return_on_storage_failure(self) -> None:
        clock = Mock()
        clock.now.return_value = self.clock.instant
        storage = Mock()
        storage.save_session.side_effect = RuntimeError("storage unavailable")
        creator = SessionCreationService(storage, clock, self.lifetime)
        with patch("backend.session_creation.generate_session_reference", return_value="synthetic-details-reference"):
            with self.assertRaisesRegex(RuntimeError, "storage unavailable") as failure:
                creator.create_session_details()
        self.assertNotIn("synthetic-details-reference", str(failure.exception))
        clock.now.assert_called_once_with()
        storage.save_session.assert_called_once()

    def test_legacy_create_session_returns_string_after_one_write(self) -> None:
        clock = Mock()
        clock.now.return_value = self.clock.instant
        storage = Mock()
        creator = SessionCreationService(storage, clock, self.lifetime)
        with patch("backend.session_creation.generate_session_reference", return_value="synthetic-legacy-reference"):
            reference = creator.create_session()
        self.assertIsInstance(reference, str)
        self.assertEqual(reference, "synthetic-legacy-reference")
        clock.now.assert_called_once_with()
        storage.save_session.assert_called_once()
        self.assertEqual(storage.save_session.call_args.args[0], reference)

    def test_elapsed_times_across_autumn_london_clock_change(self) -> None:
        instant = datetime(2026, 10, 24, 10, tzinfo=ZoneInfo("Europe/London"))
        lifetime = timedelta(hours=50)
        clock = FixedClock(instant)
        creator = SessionCreationService(self.storage, clock, lifetime)

        with patch("backend.session_creation.generate_session_reference", return_value="synthetic-ref-a"):
            reference = creator.create_session()

        session = self.storage.get_session(reference)
        orders = self.storage.list_orders(session.session_id, session.customer_id)
        instant_utc = instant.astimezone(timezone.utc)
        self.assertEqual(session.expires_at.astimezone(timezone.utc) - instant_utc, lifetime)
        self.assertEqual(len(orders), 2)
        self.assertEqual(
            [order.delivery_estimate.astimezone(timezone.utc) - instant_utc for order in orders],
            [timedelta(hours=48), timedelta(hours=72)],
        )
        self.assertEqual(
            [evaluate_delivery_delay(instant, order.delivery_estimate, 48) for order in orders],
            [DeliveryDecision.NOT_MET, DeliveryDecision.MET],
        )

    def test_two_sessions_have_distinct_scopes_and_do_not_share_orders(self) -> None:
        with (
            patch("backend.session_creation.generate_session_reference", side_effect=["synthetic-ref-a", "synthetic-ref-b"]),
            patch("backend.session_creation.uuid4", side_effect=[UUID(int=n) for n in range(1, 9)]),
        ):
            first = self.creator.create_session()
            second = self.creator.create_session()

        self.assertNotEqual(self.validator.validate(first).session_id, self.validator.validate(second).session_id)
        self.assertNotEqual(self.validator.validate(first).customer_id, self.validator.validate(second).customer_id)
        first_orders = self.orders.list_orders(first)
        second_orders = self.orders.list_orders(second)
        self.assertEqual(len(first_orders), 2)
        self.assertEqual(len(second_orders), 2)
        for order in second_orders:
            self.assertIsNone(self.orders.get_order(first, order.order_id))
        for order in first_orders:
            self.assertIsNone(self.orders.get_order(second, order.order_id))

    def test_expiration_uses_injected_clock_and_lifetime(self) -> None:
        with patch("backend.session_creation.generate_session_reference", return_value="synthetic-ref-a"):
            reference = self.creator.create_session()
        self.assertEqual(self.storage.get_session(reference).expires_at, self.clock.instant + self.lifetime)
        self.clock.instant += self.lifetime
        with self.assertRaises(InvalidSessionError):
            self.validator.validate(reference)

    def test_storage_failure_does_not_return_usable_reference(self) -> None:
        failing_storage = Mock()
        failing_storage.save_session.side_effect = RuntimeError("storage unavailable")
        creator = SessionCreationService(failing_storage, self.clock, self.lifetime)
        with patch("backend.session_creation.generate_session_reference", return_value="synthetic-ref-a"):
            with self.assertRaisesRegex(RuntimeError, "storage unavailable"):
                creator.create_session()
        failing_storage.save_session.assert_called_once()
        with self.assertRaises(InvalidSessionError):
            self.validator.validate("synthetic-ref-a")

    def test_reference_is_not_logged_or_printed(self) -> None:
        with (
            patch("backend.session_creation.generate_session_reference", return_value="synthetic-ref-a"),
            patch("logging.Logger._log") as log,
            patch("builtins.print") as output,
        ):
            self.assertEqual(self.creator.create_session(), "synthetic-ref-a")
        log.assert_not_called()
        output.assert_not_called()

    def test_duplicate_reference_does_not_replace_existing_session(self) -> None:
        with patch("backend.session_creation.generate_session_reference", return_value="synthetic-ref-a"):
            self.creator.create_session()
            original = self.storage.get_session("synthetic-ref-a")
            with self.assertRaisesRegex(ValueError, "reference unavailable"):
                self.creator.create_session()
        self.assertEqual(self.storage.get_session("synthetic-ref-a"), original)
        self.assertEqual(len(self.orders.list_orders("synthetic-ref-a")), 2)
