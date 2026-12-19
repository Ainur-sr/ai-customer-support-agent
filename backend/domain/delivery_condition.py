"""Pure evaluation logic for customer support delivery delay conditions."""

from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Optional

MIN_THRESHOLD_HOURS = 1
MAX_THRESHOLD_HOURS = 720


class DeliveryDecision(Enum):
    """Possible evaluation outcomes for a delivery delay condition."""

    MET = "MET"
    NOT_MET = "NOT_MET"
    UNKNOWN = "UNKNOWN"


def _validate_aware_datetime(value: object, field_name: str) -> datetime:
    """Validate that a value is a timezone-aware datetime instance."""
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a datetime instance.")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime.")
    return value


def _validate_threshold_hours(threshold_hours: object) -> int:
    """Validate that threshold_hours is an integer between 1 and 720 inclusive."""
    if isinstance(threshold_hours, bool) or not isinstance(threshold_hours, int):
        raise ValueError("threshold_hours must be an integer, not a boolean or other type.")
    if threshold_hours < MIN_THRESHOLD_HOURS or threshold_hours > MAX_THRESHOLD_HOURS:
        raise ValueError(
            f"threshold_hours must be between {MIN_THRESHOLD_HOURS} and {MAX_THRESHOLD_HOURS} inclusive."
        )
    return threshold_hours


def evaluate_delivery_delay(
    requested_at: datetime,
    eta_at: Optional[datetime],
    threshold_hours: int,
) -> DeliveryDecision:
    """Evaluate whether an order ETA exceeds the allowed delivery threshold.

    Args:
        requested_at: Required timezone-aware datetime when the request or order
            reference time was recorded.
        eta_at: Optional timezone-aware datetime of the estimated delivery time.
        threshold_hours: Integer delay threshold in hours (1 to 720 inclusive).

    Returns:
        DeliveryDecision.UNKNOWN if eta_at is None and all other inputs are valid.
        DeliveryDecision.MET if eta_at (in UTC) is strictly later than
            requested_at (in UTC) plus threshold_hours.
        DeliveryDecision.NOT_MET if eta_at (in UTC) is at or before the threshold.

    Raises:
        ValueError: If requested_at is missing/invalid/naive, eta_at is provided
            and invalid/naive, or threshold_hours is not an integer in [1, 720].
    """
    validated_requested_at = _validate_aware_datetime(requested_at, "requested_at")
    validated_threshold = _validate_threshold_hours(threshold_hours)

    if eta_at is None:
        return DeliveryDecision.UNKNOWN

    validated_eta_at = _validate_aware_datetime(eta_at, "eta_at")

    requested_utc = validated_requested_at.astimezone(timezone.utc)
    eta_utc = validated_eta_at.astimezone(timezone.utc)
    threshold_deadline_utc = requested_utc + timedelta(hours=validated_threshold)

    if eta_utc > threshold_deadline_utc:
        return DeliveryDecision.MET
    return DeliveryDecision.NOT_MET
