"""Evaluate synthetic cancellation facts without changing orders or payments."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum

from backend.domain.delivery_condition import DeliveryDecision, evaluate_delivery_delay


MAX_ETA_AGE = timedelta(minutes=5)


class CancellationReason(Enum):
    """Preliminary outcomes for the supported whole-order cancellation policy."""

    ELIGIBLE = "ELIGIBLE"
    ALREADY_CANCELLED = "ALREADY_CANCELLED"
    ORDER_NOT_CANCELLABLE = "ORDER_NOT_CANCELLABLE"
    EXISTING_REFUND = "EXISTING_REFUND"
    PAYMENT_REVIEW = "PAYMENT_REVIEW"
    DELIVERY_UNKNOWN = "DELIVERY_UNKNOWN"
    DELIVERY_STALE = "DELIVERY_STALE"
    DELIVERY_INVALID = "DELIVERY_INVALID"
    CONDITION_NOT_MET = "CONDITION_NOT_MET"


@dataclass(frozen=True)
class CancellationFacts:
    """Explicit backend facts, separate from the existing order-read model.

    The application service must obtain these facts from authorized,
    authoritative records. Client or model output is not a source of authority.
    """

    order_status: str
    order_total_minor: int
    order_currency: str
    payment_status: str
    payment_count: int
    captured_minor: int
    payment_currency: str
    refund_count: int
    refunded_minor: int
    eta_at: datetime | None
    eta_as_of: datetime | None
    eta_quality: str


@dataclass(frozen=True)
class CancellationEligibility:
    """A preliminary decision, without consent or permission to execute it."""

    reason: CancellationReason
    refundable_minor: int | None = None
    currency: str | None = None

    @property
    def eligible(self) -> bool:
        return self.reason is CancellationReason.ELIGIBLE


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def validate_cancellation_facts(facts: CancellationFacts) -> None:
    """Validate scalar fields and amount invariants without deciding eligibility."""
    if not isinstance(facts, CancellationFacts):
        raise ValueError("Cancellation facts are required")
    for name in ("order_status", "order_currency", "payment_status", "payment_currency", "eta_quality"):
        value = getattr(facts, name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a nonempty string")
    for name in ("order_total_minor", "payment_count", "captured_minor", "refund_count", "refunded_minor"):
        value = getattr(facts, name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a nonnegative integer")
    if facts.refunded_minor > facts.captured_minor:
        raise ValueError("Refunded amount exceeds the captured amount")


def evaluate_cancellation_eligibility(
    facts: CancellationFacts, requested_at: datetime, checked_at: datetime, threshold_hours: int,
) -> CancellationEligibility:
    """Check a preliminary whole-order cancellation using explicit UTC instants.

    Only a PROCESSING order with one full CAPTURED payment in MXN and no
    existing refund can qualify. ETA must be exact, future, and observed no
    more than five minutes before checked_at. The strict delivery threshold
    stays anchored to requested_at. Validate all inputs before any decision.
    This function performs no authorization, persistence, or external calls.
    """
    validate_cancellation_facts(facts)
    request_utc = _utc(requested_at, "requested_at")
    checked_utc = _utc(checked_at, "checked_at")
    eta_utc = _utc(facts.eta_at, "eta_at") if facts.eta_at is not None else None
    observed_utc = _utc(facts.eta_as_of, "eta_as_of") if facts.eta_as_of is not None else None
    if checked_utc < request_utc:
        raise ValueError("checked_at cannot precede requested_at")
    try:
        delivery = evaluate_delivery_delay(request_utc, eta_utc, threshold_hours)
    except OverflowError:
        raise ValueError("Delivery deadline is outside the datetime range") from None

    if facts.order_status == "CANCELLED":
        return CancellationEligibility(CancellationReason.ALREADY_CANCELLED)
    if facts.order_status != "PROCESSING":
        return CancellationEligibility(CancellationReason.ORDER_NOT_CANCELLABLE)
    if facts.refund_count > 0 or facts.refunded_minor > 0:
        return CancellationEligibility(CancellationReason.EXISTING_REFUND)
    if (facts.payment_count != 1 or facts.payment_status != "CAPTURED"
            or facts.order_total_minor == 0 or facts.captured_minor != facts.order_total_minor
            or facts.order_currency != "MXN" or facts.payment_currency != facts.order_currency):
        return CancellationEligibility(CancellationReason.PAYMENT_REVIEW)
    if eta_utc is None or observed_utc is None or facts.eta_quality != "EXACT":
        return CancellationEligibility(CancellationReason.DELIVERY_UNKNOWN)
    if observed_utc > checked_utc or eta_utc <= checked_utc:
        return CancellationEligibility(CancellationReason.DELIVERY_INVALID)
    if checked_utc - observed_utc > MAX_ETA_AGE:
        return CancellationEligibility(CancellationReason.DELIVERY_STALE)
    if delivery is not DeliveryDecision.MET:
        return CancellationEligibility(CancellationReason.CONDITION_NOT_MET)
    return CancellationEligibility(CancellationReason.ELIGIBLE, facts.captured_minor, facts.order_currency)
