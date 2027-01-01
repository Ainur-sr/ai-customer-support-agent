"""Deterministic preliminary cancellation rules on synthetic backend facts."""

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.domain.cancellation_eligibility import (
    CancellationEligibility,
    CancellationFacts,
    CancellationReason,
    evaluate_cancellation_eligibility,
)


class TestCancellationEligibility(unittest.TestCase):
    def setUp(self) -> None:
        self.requested_at = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        self.checked_at = self.requested_at + timedelta(seconds=20)
        self.facts = CancellationFacts(
            order_status="PROCESSING", order_total_minor=129900, order_currency="MXN",
            payment_status="CAPTURED", payment_count=1, captured_minor=129900,
            payment_currency="MXN", refund_count=0, refunded_minor=0,
            eta_at=self.requested_at + timedelta(hours=72), eta_as_of=self.checked_at,
            eta_quality="EXACT",
        )

    def evaluate(self, facts: CancellationFacts | None = None, threshold: int = 48) -> CancellationEligibility:
        return evaluate_cancellation_eligibility(
            facts if facts is not None else self.facts, self.requested_at, self.checked_at, threshold,
        )

    def assert_denied(self, result: CancellationEligibility, reason: CancellationReason) -> None:
        self.assertFalse(result.eligible)
        self.assertEqual(result.reason, reason)
        self.assertIsNone(result.refundable_minor)
        self.assertIsNone(result.currency)

    def test_processing_fully_paid_order_qualifies_without_changing_facts(self) -> None:
        before = replace(self.facts)
        result = self.evaluate()
        self.assertTrue(result.eligible)
        self.assertEqual(result.reason, CancellationReason.ELIGIBLE)
        self.assertEqual(result.refundable_minor, 129900)
        self.assertEqual(result.currency, "MXN")
        self.assertEqual(self.facts, before)

    def test_strict_delivery_boundary(self) -> None:
        for offset, reason in ((-1, CancellationReason.CONDITION_NOT_MET),
                               (0, CancellationReason.CONDITION_NOT_MET), (1, CancellationReason.ELIGIBLE)):
            with self.subTest(offset_seconds=offset):
                facts = replace(self.facts, eta_at=self.requested_at + timedelta(hours=48, seconds=offset))
                result = self.evaluate(facts)
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.eligible, offset == 1)

    def test_non_48_hour_threshold_is_used(self) -> None:
        facts = replace(self.facts, eta_at=self.requested_at + timedelta(hours=24, seconds=1))
        self.assertEqual(self.evaluate(facts, 24).reason, CancellationReason.ELIGIBLE)
        self.assert_denied(self.evaluate(facts, 48), CancellationReason.CONDITION_NOT_MET)

    def test_later_check_keeps_the_original_request_deadline(self) -> None:
        checked_at = self.requested_at + timedelta(minutes=10)
        facts = replace(self.facts, eta_at=self.requested_at + timedelta(hours=48, seconds=1),
                        eta_as_of=checked_at)
        result = evaluate_cancellation_eligibility(facts, self.requested_at, checked_at, 48)
        self.assertEqual(result.reason, CancellationReason.ELIGIBLE)

    def test_only_processing_orders_qualify(self) -> None:
        for status in ("SHIPPED", "DELIVERED", "UNKNOWN", "processing"):
            with self.subTest(status=status):
                self.assert_denied(self.evaluate(replace(self.facts, order_status=status)),
                                   CancellationReason.ORDER_NOT_CANCELLABLE)
        self.assert_denied(self.evaluate(replace(self.facts, order_status="CANCELLED")),
                           CancellationReason.ALREADY_CANCELLED)

    def test_payment_requires_one_full_capture_in_the_supported_currency(self) -> None:
        variants = (
            {"payment_count": 0}, {"payment_count": 2}, {"payment_status": "PENDING"},
            {"payment_status": "UNKNOWN"}, {"captured_minor": 0}, {"captured_minor": 129899},
            {"captured_minor": 129901}, {"order_total_minor": 0, "captured_minor": 0},
            {"payment_currency": "USD"}, {"order_currency": "USD", "payment_currency": "USD"},
        )
        for changes in variants:
            with self.subTest(changes=changes):
                self.assert_denied(self.evaluate(replace(self.facts, **changes)),
                                   CancellationReason.PAYMENT_REVIEW)

    def test_any_existing_refund_blocks_a_new_obligation(self) -> None:
        for changes in ({"refund_count": 1}, {"refunded_minor": 1},
                        {"refund_count": 1, "refunded_minor": 129900}):
            with self.subTest(changes=changes):
                self.assert_denied(self.evaluate(replace(self.facts, **changes)),
                                   CancellationReason.EXISTING_REFUND)

    def test_missing_or_inexact_delivery_data_is_unknown(self) -> None:
        for changes in ({"eta_at": None}, {"eta_as_of": None}, {"eta_quality": "UNKNOWN"},
                        {"eta_quality": "RANGE"}, {"eta_quality": "DATE_ONLY"}):
            with self.subTest(changes=changes):
                self.assert_denied(self.evaluate(replace(self.facts, **changes)),
                                   CancellationReason.DELIVERY_UNKNOWN)

    def test_eta_freshness_boundary_is_inclusive_at_five_minutes(self) -> None:
        facts = replace(self.facts, eta_as_of=self.checked_at - timedelta(minutes=5))
        self.assertEqual(self.evaluate(facts).reason, CancellationReason.ELIGIBLE)
        self.assert_denied(self.evaluate(replace(facts, eta_as_of=facts.eta_as_of - timedelta(microseconds=1))),
                           CancellationReason.DELIVERY_STALE)

    def test_future_observation_or_nonfuture_eta_is_invalid(self) -> None:
        for changes in ({"eta_as_of": self.checked_at + timedelta(microseconds=1)},
                        {"eta_at": self.checked_at}, {"eta_at": self.checked_at - timedelta(seconds=1)}):
            with self.subTest(changes=changes):
                self.assert_denied(self.evaluate(replace(self.facts, **changes)),
                                   CancellationReason.DELIVERY_INVALID)

    def test_equivalent_instants_with_different_offsets_agree(self) -> None:
        local = timezone(timedelta(hours=-6))
        facts = replace(self.facts, eta_at=self.facts.eta_at.astimezone(local),
                        eta_as_of=self.facts.eta_as_of.astimezone(local))
        result = evaluate_cancellation_eligibility(
            facts, self.requested_at.astimezone(local), self.checked_at.astimezone(local), 48,
        )
        self.assertEqual(result, self.evaluate())

    def test_freshness_uses_utc_across_a_daylight_saving_fallback(self) -> None:
        london = ZoneInfo("Europe/London")
        requested_at = datetime(2026, 10, 25, 1, tzinfo=london, fold=0)
        checked_at = datetime(2026, 10, 25, 1, 4, tzinfo=london, fold=1)
        observed_at = datetime(2026, 10, 25, 1, 59, tzinfo=london, fold=0)
        facts = replace(self.facts, eta_at=requested_at.astimezone(timezone.utc) + timedelta(hours=72),
                        eta_as_of=observed_at)
        result = evaluate_cancellation_eligibility(facts, requested_at, checked_at, 48)
        self.assertEqual(result.reason, CancellationReason.ELIGIBLE)

    def test_invalid_thresholds_are_rejected_even_without_eta_or_for_shipped_orders(self) -> None:
        for threshold in (0, 721, True, False, 2.5, "48", None):
            for facts in (self.facts, replace(self.facts, eta_at=None),
                          replace(self.facts, order_status="SHIPPED")):
                with self.subTest(threshold=threshold, status=facts.order_status, eta_missing=facts.eta_at is None):
                    with self.assertRaises(ValueError):
                        self.evaluate(facts, threshold)

    def test_invalid_or_naive_times_are_rejected(self) -> None:
        naive = self.requested_at.replace(tzinfo=None)
        for field in ("requested_at", "checked_at", "eta_at", "eta_as_of"):
            for value in (naive, "2027-01-01T12:00:00Z"):
                with self.subTest(field=field, value=value):
                    facts = replace(self.facts, **{field: value}) if field.startswith("eta_") else self.facts
                    with self.assertRaises(ValueError):
                        evaluate_cancellation_eligibility(
                            facts, value if field == "requested_at" else self.requested_at,
                            value if field == "checked_at" else self.checked_at, 48,
                        )
        for requested, checked in ((None, self.checked_at), (self.requested_at, None),
                                   (self.checked_at, self.requested_at)):
            with self.subTest(requested=requested, checked=checked):
                with self.assertRaises(ValueError):
                    evaluate_cancellation_eligibility(self.facts, requested, checked, 48)

    def test_invalid_amounts_counts_and_text_are_rejected(self) -> None:
        numeric_fields = ("order_total_minor", "payment_count", "captured_minor", "refund_count", "refunded_minor")
        for field in numeric_fields:
            for value in (-1, True, False, 1.5, "1", None):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        self.evaluate(replace(self.facts, **{field: value}))
        for field in ("order_status", "order_currency", "payment_status", "payment_currency", "eta_quality"):
            for value in ("", " ", None, 123):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        self.evaluate(replace(self.facts, **{field: value}))
        with self.assertRaises(ValueError):
            self.evaluate(replace(self.facts, refunded_minor=129901))

    def test_missing_eta_does_not_bypass_other_input_validation(self) -> None:
        for changes in ({"captured_minor": True}, {"eta_as_of": self.checked_at.replace(tzinfo=None)}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.evaluate(replace(self.facts, eta_at=None, **changes))

    def test_missing_or_incorrect_fact_container_is_rejected(self) -> None:
        for facts in (None, {}, "synthetic-invalid-facts"):
            with self.subTest(facts=facts):
                with self.assertRaises(ValueError):
                    evaluate_cancellation_eligibility(facts, self.requested_at, self.checked_at, 48)

    def test_unrepresentable_deadline_is_rejected(self) -> None:
        latest = datetime.max.replace(tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "deadline"):
            evaluate_cancellation_eligibility(replace(self.facts, eta_at=latest), latest, latest, 1)
