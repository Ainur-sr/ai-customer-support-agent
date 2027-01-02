"""Local proposal lifecycle with session validation before every operation."""

from datetime import datetime

from backend.cancellation_proposal_repository import (
    CancellationProposalConflictError,
    CancellationProposalRepository,
    CancellationProposalState,
    StoredCancellationProposal,
)
from backend.domain.cancellation_proposal import (
    CancellationPreparation,
    CancellationSnapshot,
    prepare_cancellation_proposal,
)
from backend.domain.clock import Clock
from backend.session_service import SessionValidationService


class CancellationProposalService:
    """Prepare and manage proposals from trusted internal snapshots.

    Snapshot reads and conversation authorization are still caller duties.
    Never accept a client-provided snapshot as authoritative backend data.
    No HTTP route, confirmation, order write, or refund is implemented here.
    """

    def __init__(self, sessions: SessionValidationService, proposals: CancellationProposalRepository,
                 clock: Clock) -> None:
        self._sessions = sessions
        self._proposals = proposals
        self._clock = clock

    def prepare(self, session_reference: str, snapshot: CancellationSnapshot, conversation_id: str,
                requested_at: datetime, threshold_hours: int) -> CancellationPreparation:
        """Validate the session, prepare a proposal, and return only after save."""
        session = self._sessions.validate(session_reference)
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
