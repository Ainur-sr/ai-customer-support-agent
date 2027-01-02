"""Prepare immutable, unsaved cancellation proposals from trusted snapshots."""

import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import Enum

from backend.domain.cancellation_eligibility import (
    CancellationEligibility,
    CancellationFacts,
    evaluate_cancellation_eligibility,
    validate_cancellation_facts,
)
from backend.domain.session import Session


PROPOSAL_LIFETIME = timedelta(minutes=10)


@dataclass(frozen=True)
class CancellationSnapshot:
    """Backend snapshot for one authorized order and its associated payment.

    The application service and its source must read and verify associations.
    Versions identify semantic changes in the order, delivery, payment, and
    policy. Existing order-read records are not converted into these facts.
    """

    session_id: str = field(repr=False)
    customer_id: str = field(repr=False)
    order_id: str
    product: str
    payment_id: str = field(repr=False)
    original_method_ref: str = field(repr=False)
    facts: CancellationFacts = field(repr=False)
    order_version: int
    delivery_version: int
    payment_version: int
    policy_version: str


@dataclass(frozen=True)
class CancellationProposal:
    """An unsaved proposal that does not represent customer confirmation."""

    proposal_ref: str = field(repr=False)
    conversation_id: str = field(repr=False)
    snapshot: CancellationSnapshot = field(repr=False)
    requested_at: datetime
    threshold_hours: int
    deadline_at: datetime
    created_at: datetime
    expires_at: datetime
    action: str = field(default="CANCEL_ORDER", init=False)


@dataclass(frozen=True)
class CancellationPreparation:
    """Return an eligibility decision and a proposal only when eligible."""

    eligibility: CancellationEligibility
    proposal: CancellationProposal | None = field(repr=False)


class CancellationRevalidationReason(Enum):
    VALID = "VALID"
    NOT_FOUND = "NOT_FOUND"
    NOT_OPEN = "NOT_OPEN"
    EXPIRED = "EXPIRED"
    STALE_PROPOSAL = "STALE_PROPOSAL"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"


@dataclass(frozen=True)
class CancellationRevalidation:
    """A preliminary check, without consent, reservation, or execution."""

    reason: CancellationRevalidationReason
    eligibility: CancellationEligibility | None = None
    proposal_version: int | None = None

    @property
    def valid(self) -> bool:
        return self.reason is CancellationRevalidationReason.VALID


def _nonempty(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def validate_cancellation_snapshot(snapshot: CancellationSnapshot) -> None:
    """Validate an explicit backend snapshot without assuming a current clock."""
    if not isinstance(snapshot, CancellationSnapshot):
        raise ValueError("A cancellation snapshot is required")
    for name in ("session_id", "customer_id", "order_id", "product", "payment_id",
                 "original_method_ref", "policy_version"):
        _nonempty(getattr(snapshot, name), name)
    for name in ("order_version", "delivery_version", "payment_version"):
        version = getattr(snapshot, name)
        if isinstance(version, bool) or not isinstance(version, int) or version < 0:
            raise ValueError(f"{name} must be a nonnegative integer")
    validate_cancellation_facts(snapshot.facts)
    if snapshot.facts.eta_at is not None:
        _utc(snapshot.facts.eta_at, "eta_at")
    if snapshot.facts.eta_as_of is not None:
        _utc(snapshot.facts.eta_as_of, "eta_as_of")


def prepare_cancellation_proposal(
    snapshot: CancellationSnapshot,
    session: Session,
    conversation_id: str,
    requested_at: datetime,
    prepared_at: datetime,
    threshold_hours: int,
) -> CancellationPreparation:
    """Prepare a proposal for a previously validated session and backend facts.

    The caller must authorize the conversation and obtain the snapshot from
    trusted records. This function checks the supplied scope and expiration,
    reuses eligibility rules, and caps the proposal at ten minutes or session
    expiration. It does not resolve credentials, store or consume a proposal,
    authorize confirmation, or change an order or payment.
    """
    validate_cancellation_snapshot(snapshot)
    if not isinstance(session, Session):
        raise ValueError("A validated session is required")
    _nonempty(session.session_id, "session_id")
    _nonempty(session.customer_id, "customer_id")
    _nonempty(conversation_id, "conversation_id")
    request_utc = _utc(requested_at, "requested_at")
    prepared_utc = _utc(prepared_at, "prepared_at")
    session_expiry = _utc(session.expires_at, "session expiration")
    if (snapshot.session_id, snapshot.customer_id) != (session.session_id, session.customer_id):
        raise ValueError("Cancellation snapshot is outside the session scope")
    if prepared_utc >= session_expiry:
        raise ValueError("Session is unavailable")

    eligibility = evaluate_cancellation_eligibility(snapshot.facts, request_utc, prepared_utc, threshold_hours)
    if not eligibility.eligible:
        return CancellationPreparation(eligibility, None)

    normalized_facts = replace(
        snapshot.facts,
        eta_at=_utc(snapshot.facts.eta_at, "eta_at"),
        eta_as_of=_utc(snapshot.facts.eta_as_of, "eta_as_of"),
    )
    proposal = CancellationProposal(
        proposal_ref=secrets.token_urlsafe(32),
        conversation_id=conversation_id,
        snapshot=replace(snapshot, facts=normalized_facts),
        requested_at=request_utc,
        threshold_hours=threshold_hours,
        deadline_at=request_utc + timedelta(hours=threshold_hours),
        created_at=prepared_utc,
        expires_at=prepared_utc + min(PROPOSAL_LIFETIME, session_expiry - prepared_utc),
    )
    return CancellationPreparation(eligibility, proposal)


def _comparison_snapshot(snapshot: CancellationSnapshot) -> CancellationSnapshot:
    # Observation freshness is checked separately from the proposed facts.
    return replace(snapshot, facts=replace(snapshot.facts, eta_at=_utc(snapshot.facts.eta_at, "eta_at"),
                                           eta_as_of=None))


def revalidate_cancellation_proposal(
    proposal: CancellationProposal, current_snapshot: CancellationSnapshot, checked_at: datetime,
) -> CancellationRevalidation:
    """Compare a trusted current snapshot with the originally prepared proposal.

    Session authentication and the stored OPEN state are application duties.
    Freshness is checked at checked_at, while the delivery condition remains
    anchored to the original request. A refreshed observation timestamp alone
    does not change proposed facts. This check does not execute cancellation.
    """
    if not isinstance(proposal, CancellationProposal):
        raise ValueError("A prepared cancellation proposal is required")
    validate_cancellation_snapshot(proposal.snapshot)
    validate_cancellation_snapshot(current_snapshot)
    original = proposal.snapshot
    if (current_snapshot.session_id, current_snapshot.customer_id, current_snapshot.order_id) != (
        original.session_id, original.customer_id, original.order_id,
    ):
        raise ValueError("Current snapshot is outside the proposal scope")
    request_utc = _utc(proposal.requested_at, "requested_at")
    created_utc = _utc(proposal.created_at, "created_at")
    checked_utc = _utc(checked_at, "checked_at")
    expiry_utc = _utc(proposal.expires_at, "expires_at")
    deadline_utc = _utc(proposal.deadline_at, "deadline_at")
    if checked_utc < created_utc or expiry_utc <= created_utc or expiry_utc - created_utc > PROPOSAL_LIFETIME:
        raise ValueError("Invalid proposal timing")
    original_eligibility = evaluate_cancellation_eligibility(
        original.facts, request_utc, created_utc, proposal.threshold_hours,
    )
    current_eligibility = evaluate_cancellation_eligibility(
        current_snapshot.facts, request_utc, checked_utc, proposal.threshold_hours,
    )
    if deadline_utc != request_utc + timedelta(hours=proposal.threshold_hours):
        raise ValueError("Proposal deadline differs from the original condition")
    if checked_utc >= expiry_utc:
        return CancellationRevalidation(CancellationRevalidationReason.EXPIRED)
    if not current_eligibility.eligible:
        return CancellationRevalidation(CancellationRevalidationReason.NOT_ELIGIBLE, current_eligibility)
    if not original_eligibility.eligible or _comparison_snapshot(original) != _comparison_snapshot(current_snapshot):
        return CancellationRevalidation(CancellationRevalidationReason.STALE_PROPOSAL)
    return CancellationRevalidation(CancellationRevalidationReason.VALID, current_eligibility)
