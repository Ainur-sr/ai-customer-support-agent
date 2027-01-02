"""Local proposal lifecycle with session validation before every operation."""

from dataclasses import replace
from datetime import datetime

from backend.cancellation_proposal_repository import (
    CancellationProposalConflictError,
    CancellationProposalRepository,
    CancellationProposalState,
    StoredCancellationProposal,
)
from backend.cancellation_snapshot_repository import CancellationSnapshotRepository
from backend.domain.cancellation_proposal import (
    CancellationPreparation,
    CancellationProposal,
    CancellationRevalidation,
    CancellationRevalidationReason,
    CancellationSnapshot,
    prepare_cancellation_proposal,
    revalidate_cancellation_proposal,
    validate_cancellation_snapshot,
)
from backend.domain.clock import Clock
from backend.domain.session import Session
from backend.session_service import SessionValidationService


class CancellationProposalService:
    """Prepare and manage proposals using snapshots loaded from backend storage.

    Session scope is validated before snapshot reads. Conversation ownership
    remains a caller duty. Snapshot facts are never accepted from a client.
    No HTTP route, confirmation, order write, or refund is implemented here.
    """

    def __init__(self, sessions: SessionValidationService, proposals: CancellationProposalRepository,
                 clock: Clock, snapshots: CancellationSnapshotRepository) -> None:
        self._sessions = sessions
        self._proposals = proposals
        self._clock = clock
        self._snapshots = snapshots

    def _snapshot(self, session: Session, order_id: str) -> CancellationSnapshot | None:
        snapshot = self._snapshots.get_snapshot(session.session_id, session.customer_id, order_id)
        if snapshot is not None:
            validate_cancellation_snapshot(snapshot)
            if (snapshot.session_id, snapshot.customer_id, snapshot.order_id) != (
                session.session_id, session.customer_id, order_id,
            ):
                raise ValueError("Invalid cancellation snapshot context")
        return snapshot

    def prepare(self, session_reference: str, order_id: str, conversation_id: str,
                requested_at: datetime, threshold_hours: int) -> CancellationPreparation | None:
        """Validate the session, prepare a proposal, and return only after save."""
        session = self._sessions.validate(session_reference)
        snapshot = self._snapshot(session, order_id)
        if snapshot is None:
            self._proposals.invalidate_active(session.session_id, session.customer_id, conversation_id)
            return None
        result = prepare_cancellation_proposal(
            snapshot, session, conversation_id, requested_at, self._clock.now(), threshold_hours,
        )
        if result.proposal is not None:
            stored = self._proposals.save(result.proposal)
            if (not isinstance(stored, StoredCancellationProposal) or stored.proposal != result.proposal
                    or stored.state is not CancellationProposalState.OPEN):
                raise CancellationProposalConflictError("Proposal was not stored as active")
        else:
            self._proposals.invalidate_active(session.session_id, session.customer_id, conversation_id)
        return result

    def get(self, session_reference: str, conversation_id: str,
            proposal_ref: str) -> StoredCancellationProposal | None:
        session = self._sessions.validate(session_reference)
        return self._proposals.get(session.session_id, session.customer_id, conversation_id, proposal_ref)

    def decline(self, session_reference: str, conversation_id: str,
                proposal_ref: str) -> StoredCancellationProposal | None:
        session = self._sessions.validate(session_reference)
        return self._proposals.decline(session.session_id, session.customer_id, conversation_id, proposal_ref)

    def invalidate_current(self, session_reference: str, conversation_id: str) -> StoredCancellationProposal | None:
        session = self._sessions.validate(session_reference)
        return self._proposals.invalidate_active(session.session_id, session.customer_id, conversation_id)

    def _checked_record(self, session: Session, conversation_id: str,
                        proposal_ref: str) -> StoredCancellationProposal | None:
        stored = self._proposals.get(session.session_id, session.customer_id, conversation_id, proposal_ref)
        if stored is None:
            return None
        if (not isinstance(stored, StoredCancellationProposal)
                or not isinstance(stored.proposal, CancellationProposal)
                or not isinstance(stored.proposal.snapshot, CancellationSnapshot)
                or not isinstance(stored.state, CancellationProposalState)
                or isinstance(stored.version, bool) or not isinstance(stored.version, int) or stored.version < 1):
            raise ValueError("Invalid stored cancellation proposal")
        proposal = stored.proposal
        if (proposal.snapshot.session_id, proposal.snapshot.customer_id, proposal.conversation_id,
                proposal.proposal_ref) != (session.session_id, session.customer_id, conversation_id, proposal_ref):
            raise ValueError("Invalid stored cancellation proposal context")
        return stored

    @staticmethod
    def _unavailable(stored: StoredCancellationProposal | None) -> CancellationRevalidation | None:
        if stored is None:
            return CancellationRevalidation(CancellationRevalidationReason.NOT_FOUND)
        if stored.state is CancellationProposalState.EXPIRED:
            return CancellationRevalidation(CancellationRevalidationReason.EXPIRED, proposal_version=stored.version)
        if stored.state is not CancellationProposalState.OPEN:
            return CancellationRevalidation(CancellationRevalidationReason.NOT_OPEN, proposal_version=stored.version)
        return None

    def revalidate(self, session_reference: str, conversation_id: str,
                   proposal_ref: str) -> CancellationRevalidation:
        """Check an OPEN proposal against trusted current facts, without execution.

        A valid result exposes the observed record version for a future atomic
        confirmation. It is not a reservation or customer consent. Snapshot
        reads use the order from the stored proposal. Conversation ownership
        remains a caller responsibility.
        """
        session = self._sessions.validate(session_reference)
        stored = self._checked_record(session, conversation_id, proposal_ref)
        unavailable = self._unavailable(stored)
        if unavailable is not None:
            return unavailable
        current_snapshot = self._snapshot(session, stored.proposal.snapshot.order_id)
        result = (revalidate_cancellation_proposal(stored.proposal, current_snapshot, self._clock.now())
                  if current_snapshot is not None else CancellationRevalidation(CancellationRevalidationReason.NOT_FOUND))
        if result.reason in (CancellationRevalidationReason.STALE_PROPOSAL,
                              CancellationRevalidationReason.NOT_ELIGIBLE, CancellationRevalidationReason.NOT_FOUND):
            try:
                closed = self._proposals.invalidate(
                    session.session_id, session.customer_id, conversation_id, proposal_ref,
                    expected_version=stored.version,
                )
            except CancellationProposalConflictError:
                closed = None
            if closed is not None:
                if (not isinstance(closed, StoredCancellationProposal) or closed.proposal != stored.proposal
                        or closed.state is not CancellationProposalState.INVALIDATED
                        or isinstance(closed.version, bool) or not isinstance(closed.version, int)
                        or closed.version != stored.version + 1):
                    raise ValueError("Invalid proposal invalidation result")
                return replace(result, proposal_version=closed.version)

        latest = self._checked_record(session, conversation_id, proposal_ref)
        unavailable = self._unavailable(latest)
        if unavailable is not None:
            return unavailable
        if latest.version != stored.version or latest.proposal != stored.proposal:
            return CancellationRevalidation(CancellationRevalidationReason.STALE_PROPOSAL,
                                            proposal_version=latest.version)
        if result.reason in (CancellationRevalidationReason.STALE_PROPOSAL,
                              CancellationRevalidationReason.NOT_ELIGIBLE, CancellationRevalidationReason.NOT_FOUND):
            raise CancellationProposalConflictError("Proposal invalidation could not be verified")
        return replace(result, proposal_version=latest.version)
