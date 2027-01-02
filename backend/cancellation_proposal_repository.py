"""Scoped, process-local proposal storage with terminal lifecycle states."""

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from threading import Lock
from typing import Protocol

from backend.domain.cancellation_proposal import PROPOSAL_LIFETIME, CancellationProposal, CancellationSnapshot
from backend.domain.clock import Clock


class CancellationProposalState(Enum):
    OPEN = "OPEN"
    DECLINED = "DECLINED"
    EXPIRED = "EXPIRED"
    INVALIDATED = "INVALIDATED"


class CancellationProposalConflictError(ValueError):
    """An existing proposal reference is bound to different data."""


@dataclass(frozen=True)
class StoredCancellationProposal:
    """An immutable stored view, with a version for each state transition."""

    proposal: CancellationProposal = field(repr=False)
    state: CancellationProposalState
    version: int


class CancellationProposalRepository(Protocol):
    """Store trusted prepared proposals using caller-validated session scope."""

    def save(self, proposal: CancellationProposal) -> StoredCancellationProposal:
        ...

    def get(self, session_id: str, customer_id: str, conversation_id: str,
            proposal_ref: str) -> StoredCancellationProposal | None:
        ...

    def decline(self, session_id: str, customer_id: str, conversation_id: str,
                proposal_ref: str) -> StoredCancellationProposal | None:
        ...

    def invalidate(self, session_id: str, customer_id: str, conversation_id: str,
                   proposal_ref: str, expected_version: int) -> StoredCancellationProposal | None:
        ...

    def invalidate_active(self, session_id: str, customer_id: str,
                          conversation_id: str) -> StoredCancellationProposal | None:
        ...


def _text(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Nonempty proposal context is required")


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Proposal times and clock must be timezone-aware")
    return value.astimezone(timezone.utc)


def _conversation(session_id: str, customer_id: str, conversation_id: str) -> tuple[str, str, str]:
    for value in (session_id, customer_id, conversation_id):
        _text(value)
    return session_id, customer_id, conversation_id


class InMemoryCancellationProposalRepository:
    """Retain proposals and one OPEN proposal per scoped conversation locally.

    Only trusted objects from the domain preparer may be saved. The repository
    checks storage context and lifetime, not session authentication or current
    order/payment eligibility. Its lock covers one process only. All records,
    including terminal states and retry bindings, disappear on restart.
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._entries: dict[tuple[str, str, str], StoredCancellationProposal] = {}
        self._active: dict[tuple[str, str, str], tuple[str, str, str]] = {}
        self._lock = Lock()

    def _close(self, key: tuple[str, str, str], state: CancellationProposalState) -> StoredCancellationProposal:
        entry = self._entries[key]
        updated = replace(entry, state=state, version=entry.version + 1)
        self._entries[key] = updated
        proposal = entry.proposal
        context = (proposal.snapshot.session_id, proposal.snapshot.customer_id, proposal.conversation_id)
        if self._active.get(context) == key:
            del self._active[context]
        return updated

    def _refresh(self, key: tuple[str, str, str], now: datetime) -> StoredCancellationProposal:
        entry = self._entries[key]
        if entry.state is CancellationProposalState.OPEN and now >= _utc(entry.proposal.expires_at):
            return self._close(key, CancellationProposalState.EXPIRED)
        return entry

    def _lookup(self, key: tuple[str, str, str], conversation_id: str,
                now: datetime) -> StoredCancellationProposal | None:
        entry = self._entries.get(key)
        if entry is None or entry.proposal.conversation_id != conversation_id:
            return None
        return self._refresh(key, now)

    def save(self, proposal: CancellationProposal) -> StoredCancellationProposal:
        """Save a trusted proposal, invalidating the previous active one atomically.

        Saving the identical object again returns its current state, including
        terminal states. Reusing its scoped reference with different data fails
        before any active proposal is changed.
        """
        if not isinstance(proposal, CancellationProposal) or not isinstance(proposal.snapshot, CancellationSnapshot):
            raise ValueError("A prepared cancellation proposal is required")
        context = _conversation(proposal.snapshot.session_id, proposal.snapshot.customer_id, proposal.conversation_id)
        _text(proposal.proposal_ref)
        key = (context[0], context[1], proposal.proposal_ref)
        created, expires = _utc(proposal.created_at), _utc(proposal.expires_at)
        if expires <= created or expires - created > PROPOSAL_LIFETIME:
            raise ValueError("Invalid proposal lifetime")

        with self._lock:
            now = _utc(self._clock.now())
            existing = self._entries.get(key)
            if existing is not None:
                if existing.proposal != proposal:
                    raise CancellationProposalConflictError("Proposal reference is already bound")
                return self._refresh(key, now)
            if created > now or expires <= now:
                raise ValueError("New proposal is not active at the current time")
            active_key = self._active.get(context)
            if active_key is not None:
                previous = self._refresh(active_key, now)
                if previous.state is CancellationProposalState.OPEN:
                    self._close(active_key, CancellationProposalState.INVALIDATED)
            entry = StoredCancellationProposal(proposal, CancellationProposalState.OPEN, 1)
            self._entries[key] = entry
            self._active[context] = key
            return entry

    def get(self, session_id: str, customer_id: str, conversation_id: str,
            proposal_ref: str) -> StoredCancellationProposal | None:
        _conversation(session_id, customer_id, conversation_id)
        _text(proposal_ref)
        with self._lock:
            return self._lookup((session_id, customer_id, proposal_ref), conversation_id, _utc(self._clock.now()))

    def decline(self, session_id: str, customer_id: str, conversation_id: str,
                proposal_ref: str) -> StoredCancellationProposal | None:
        """Close an OPEN proposal; terminal states remain unchanged on retries."""
        _conversation(session_id, customer_id, conversation_id)
        _text(proposal_ref)
        key = (session_id, customer_id, proposal_ref)
        with self._lock:
            entry = self._lookup(key, conversation_id, _utc(self._clock.now()))
            if entry is not None and entry.state is CancellationProposalState.OPEN:
                return self._close(key, CancellationProposalState.DECLINED)
            return entry

    def invalidate_active(self, session_id: str, customer_id: str,
                          conversation_id: str) -> StoredCancellationProposal | None:
        """Invalidate the current proposal for a later conversation event."""
        context = _conversation(session_id, customer_id, conversation_id)
        with self._lock:
            now = _utc(self._clock.now())
            key = self._active.get(context)
            if key is None:
                return None
            entry = self._refresh(key, now)
            if entry.state is CancellationProposalState.OPEN:
                return self._close(key, CancellationProposalState.INVALIDATED)
            return entry

    def invalidate(self, session_id: str, customer_id: str, conversation_id: str,
                   proposal_ref: str, expected_version: int) -> StoredCancellationProposal | None:
        """Close only the addressed OPEN proposal at its expected version."""
        _conversation(session_id, customer_id, conversation_id)
        _text(proposal_ref)
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise ValueError("Expected proposal version must be a positive integer")
        key = (session_id, customer_id, proposal_ref)
        with self._lock:
            entry = self._lookup(key, conversation_id, _utc(self._clock.now()))
            if entry is None:
                return None
            if entry.state is not CancellationProposalState.OPEN or entry.version != expected_version:
                raise CancellationProposalConflictError("Proposal is no longer open at the expected version")
            return self._close(key, CancellationProposalState.INVALIDATED)
