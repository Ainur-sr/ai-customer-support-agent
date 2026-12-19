"""Unit tests for delivery_condition.evaluate_delivery_delay."""

from datetime import datetime, timedelta, timezone
import unittest

from backend.domain.delivery_condition import DeliveryDecision, evaluate_delivery_delay


class TestEvaluateDeliveryDelay(unittest.TestCase):
    """Deterministic unit tests for evaluate_delivery_delay."""

    def setUp(self) -> None:
        self.base_requested_at = datetime(2026, 3, 1, 10, 0, 0, tzinfo=timezone.utc)

    def test_eta_exactly_48_hours_after_requested_at_returns_not_met(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48)
        result = evaluate_delivery_delay(self.base_requested_at, eta_at, 48)
        self.assertEqual(result, DeliveryDecision.NOT_MET)

    def test_eta_one_second_before_48_hour_threshold_returns_not_met(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48) - timedelta(seconds=1)
        result = evaluate_delivery_delay(self.base_requested_at, eta_at, 48)
        self.assertEqual(result, DeliveryDecision.NOT_MET)

    def test_eta_one_second_after_48_hour_threshold_returns_met(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48, seconds=1)
        result = evaluate_delivery_delay(self.base_requested_at, eta_at, 48)
        self.assertEqual(result, DeliveryDecision.MET)

    def test_missing_eta_returns_unknown_when_other_arguments_valid(self) -> None:
        result = evaluate_delivery_delay(self.base_requested_at, None, 48)
        self.assertEqual(result, DeliveryDecision.UNKNOWN)

    def test_equivalent_instants_with_different_utc_offsets(self) -> None:
        utc_plus_2 = timezone(timedelta(hours=2))
        utc_minus_5 = timezone(timedelta(hours=-5))

        requested_at = datetime(2026, 3, 1, 12, 0, 0, tzinfo=utc_plus_2)  # 10:00 UTC
        # Exact 48h threshold instant (2026-03-03 10:00:00 UTC) expressed in UTC-5
        eta_at_threshold = datetime(2026, 3, 3, 5, 0, 0, tzinfo=utc_minus_5)
        # One second past 48h threshold expressed in UTC-5
        eta_past_threshold = datetime(2026, 3, 3, 5, 0, 1, tzinfo=utc_minus_5)

        self.assertEqual(
            evaluate_delivery_delay(requested_at, eta_at_threshold, 48),
            DeliveryDecision.NOT_MET,
        )
        self.assertEqual(
            evaluate_delivery_delay(requested_at, eta_past_threshold, 48),
            DeliveryDecision.MET,
        )

    def test_valid_threshold_other_than_48_hours_is_applied(self) -> None:
        eta_at_24h = self.base_requested_at + timedelta(hours=24)
        eta_after_24h = self.base_requested_at + timedelta(hours=24, seconds=1)

        self.assertEqual(
            evaluate_delivery_delay(self.base_requested_at, eta_at_24h, 24),
            DeliveryDecision.NOT_MET,
        )
        self.assertEqual(
            evaluate_delivery_delay(self.base_requested_at, eta_after_24h, 24),
            DeliveryDecision.MET,
        )

    def test_naive_requested_at_raises_value_error(self) -> None:
        naive_requested_at = datetime(2026, 3, 1, 10, 0, 0)
        aware_eta_at = self.base_requested_at + timedelta(hours=49)

        with self.assertRaises(ValueError):
            evaluate_delivery_delay(naive_requested_at, aware_eta_at, 48)

    def test_naive_eta_at_raises_value_error(self) -> None:
        naive_eta_at = datetime(2026, 3, 3, 11, 0, 0)

        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, naive_eta_at, 48)

    def test_invalid_threshold_zero_raises_value_error(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, eta_at, 0)

    def test_invalid_threshold_721_raises_value_error(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, eta_at, 721)

    def test_invalid_threshold_bool_true_raises_value_error(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, eta_at, True)

    def test_invalid_threshold_bool_false_raises_value_error(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, eta_at, False)

    def test_invalid_threshold_float_raises_value_error(self) -> None:
        eta_at = self.base_requested_at + timedelta(hours=48)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, eta_at, 2.5)  # type: ignore[arg-type]

    def test_missing_eta_does_not_bypass_requested_at_validation(self) -> None:
        naive_requested_at = datetime(2026, 3, 1, 10, 0, 0)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(naive_requested_at, None, 48)

    def test_missing_eta_does_not_bypass_threshold_validation(self) -> None:
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, None, 0)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(self.base_requested_at, None, 721)

    def test_threshold_1_hour_boundary(self) -> None:
        eta_at_threshold = self.base_requested_at + timedelta(hours=1)
        eta_after_threshold = self.base_requested_at + timedelta(hours=1, seconds=1)

        self.assertEqual(
            evaluate_delivery_delay(self.base_requested_at, eta_at_threshold, 1),
            DeliveryDecision.NOT_MET,
        )
        self.assertEqual(
            evaluate_delivery_delay(self.base_requested_at, eta_after_threshold, 1),
            DeliveryDecision.MET,
        )

    def test_threshold_720_hours_boundary(self) -> None:
        eta_at_threshold = self.base_requested_at + timedelta(hours=720)
        eta_after_threshold = self.base_requested_at + timedelta(hours=720, seconds=1)

        self.assertEqual(
            evaluate_delivery_delay(self.base_requested_at, eta_at_threshold, 720),
            DeliveryDecision.NOT_MET,
        )
        self.assertEqual(
            evaluate_delivery_delay(self.base_requested_at, eta_after_threshold, 720),
            DeliveryDecision.MET,
        )

    def test_requested_at_none_raises_value_error(self) -> None:
        aware_eta_at = self.base_requested_at + timedelta(hours=48)

        with self.assertRaises(ValueError):
            evaluate_delivery_delay(None, aware_eta_at, 48)
        with self.assertRaises(ValueError):
            evaluate_delivery_delay(None, None, 48)


if __name__ == "__main__":
    unittest.main()
