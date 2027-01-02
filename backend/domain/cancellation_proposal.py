"""Prepare immutable, unsaved cancellation proposals from trusted snapshots."""

import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

from backend.domain.cancellation_eligibility import (
    CancellationEligibility,
    CancellationFacts,
    evaluate_cancellation_eligibility,
)
from backend.domain.session import Session


PROPOSAL_LIFETIME = timedelta(minutes=10)


@dataclass(frozen=True)
class CancellationSnapshot:
    """Backend snapshot for one authorized order and its associated payment.

    The future application service must read and verify these associations.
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


def _nonempty(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _validate_snapshot(snapshot: CancellationSnapshot) -> None:
    if not isinstance(snapshot, CancellationSnapshot):
        raise ValueError("A cancellation snapshot is required")
    for name in ("session_id", "customer_id", "order_id", "product", "payment_id",
                 "original_method_ref", "policy_version"):
        _nonempty(getattr(snapshot, name), name)
    for name in ("order_version", "delivery_version", "payment_version"):
        version = getattr(snapshot, name)
        if isinstance(version, bool) or not isinstance(version, int) or version < 0:
            raise ValueError(f"{name} must be a nonnegative integer")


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
    _validate_snapshot(snapshot)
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
