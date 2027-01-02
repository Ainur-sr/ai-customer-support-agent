"""Session-authenticated preparation and local proposal lifecycle operations."""

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from backend.cancellation_proposal_repository import (
    CancellationProposalConflictError,
    CancellationProposalRepository,
    CancellationProposalState as State,
    InMemoryCancellationProposalRepository,
)
from backend.cancellation_proposal_service import CancellationProposalService
from backend.domain.cancellation_eligibility import CancellationFacts, CancellationReason
from backend.domain.cancellation_proposal import CancellationSnapshot
from backend.domain.session import Session
from backend.session_repository import InMemorySessionRepository
from backend.session_service import InvalidSessionError, SessionValidationService


class FixedClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestCancellationProposalService(unittest.TestCase):
    def setUp(self) -> None:
        self.requested_at = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        self.clock = FixedClock(self.requested_at)
        self.reference, self.other_reference = "synthetic-first-reference", "synthetic-other-reference"
        session = Session("session-a", "customer-a", self.requested_at + timedelta(minutes=30))
        self.sessions = SessionValidationService(InMemorySessionRepository({
            self.reference: session, self.other_reference: replace(session, session_id="session-b"),
        }), self.clock)
        self.proposals = InMemoryCancellationProposalRepository(self.clock)
        self.service = CancellationProposalService(self.sessions, self.proposals, self.clock)
        facts = CancellationFacts("PROCESSING", 129900, "MXN", "CAPTURED", 1, 129900, "MXN", 0, 0,
                                  self.requested_at + timedelta(hours=72), self.requested_at, "EXACT")
        self.snapshot = CancellationSnapshot("session-a", "customer-a", "synthetic-order", "Synthetic headphones",
                                             "synthetic-payment", "synthetic-method", facts, 7, 12, 1, "cancel-v1")

    def prepare(self, snapshot: CancellationSnapshot | None = None):
        return self.service.prepare(self.reference, snapshot if snapshot is not None else self.snapshot,
                                    "conversation-a", self.requested_at, 48)

    def test_prepare_read_decline_and_retry_leave_order_and_payment_unchanged(self) -> None:
        result = self.prepare()
        self.assertTrue(result.eligibility.eligible)
        reference = result.proposal.proposal_ref
        stored = self.service.get(self.reference, "conversation-a", reference)
        self.assertEqual((stored.state, stored.version), (State.OPEN, 1))
        declined = self.service.decline(self.reference, "conversation-a", reference)
        self.assertEqual((declined.state, declined.version), (State.DECLINED, 2))
        self.assertEqual(self.service.decline(self.reference, "conversation-a", reference), declined)
        self.assertEqual(self.snapshot.facts.order_status, "PROCESSING")
        self.assertEqual(self.snapshot.facts.captured_minor, 129900)
        self.assertEqual(self.snapshot.facts.refund_count, 0)

    def test_foreign_session_missing_and_wrong_conversation_return_none(self) -> None:
        proposal = self.prepare().proposal
        for reference, conversation, proposal_ref in (
            (self.other_reference, "conversation-a", proposal.proposal_ref),
            (self.reference, "conversation-b", proposal.proposal_ref),
            (self.reference, "conversation-a", "synthetic-missing-reference"),
        ):
            with self.subTest(reference=reference, conversation=conversation):
                self.assertIsNone(self.service.get(reference, conversation, proposal_ref))
                self.assertIsNone(self.service.decline(reference, conversation, proposal_ref))
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state, State.OPEN)

    def test_unknown_and_expired_sessions_never_access_proposal_storage(self) -> None:
        storage = Mock(spec=CancellationProposalRepository)
        service = CancellationProposalService(self.sessions, storage, self.clock)
        for reference, instant in (("synthetic-unknown-reference", self.requested_at),
                                   (self.reference, self.requested_at + timedelta(minutes=30))):
            self.clock.instant = instant
            operations = (
                lambda: service.prepare(reference, self.snapshot, "conversation-a", self.requested_at, 48),
                lambda: service.get(reference, "conversation-a", "synthetic-proposal"),
                lambda: service.decline(reference, "conversation-a", "synthetic-proposal"),
                lambda: service.invalidate_current(reference, "conversation-a"),
            )
            for operation in operations:
                with self.assertRaises(InvalidSessionError):
                    operation()
        self.assertEqual(storage.mock_calls, [])

    def test_scope_mismatch_in_snapshot_is_rejected_before_saving(self) -> None:
        storage = Mock(spec=CancellationProposalRepository)
        service = CancellationProposalService(self.sessions, storage, self.clock)
        with self.assertRaises(ValueError):
            service.prepare(self.reference, replace(self.snapshot, session_id="session-b"),
                            "conversation-a", self.requested_at, 48)
        self.assertEqual(storage.mock_calls, [])

    def test_new_proposal_invalidates_the_previous_one(self) -> None:
        first, second = self.prepare().proposal, self.prepare().proposal
        self.assertEqual(self.service.get(self.reference, "conversation-a", first.proposal_ref).state,
                         State.INVALIDATED)
        self.assertEqual(self.service.get(self.reference, "conversation-a", second.proposal_ref).state, State.OPEN)

    def test_denied_new_preparation_invalidates_the_previous_proposal(self) -> None:
        first = self.prepare().proposal
        denied = self.prepare(replace(self.snapshot, facts=replace(self.snapshot.facts, order_status="SHIPPED")))
        self.assertEqual(denied.eligibility.reason, CancellationReason.ORDER_NOT_CANCELLABLE)
        self.assertIsNone(denied.proposal)
        self.assertEqual(self.service.get(self.reference, "conversation-a", first.proposal_ref).state,
                         State.INVALIDATED)

    def test_proposal_expires_before_the_session_and_session_expiry_still_denies_reads(self) -> None:
        proposal = self.prepare().proposal
        self.clock.instant = proposal.expires_at
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state, State.EXPIRED)
        self.clock.instant = self.requested_at + timedelta(minutes=30)
        with self.assertRaises(InvalidSessionError):
            self.service.get(self.reference, "conversation-a", proposal.proposal_ref)

    def test_conversation_invalidation_does_not_cancel_or_refund_an_order(self) -> None:
        proposal = self.prepare().proposal
        invalidated = self.service.invalidate_current(self.reference, "conversation-a")
        self.assertEqual(invalidated.state, State.INVALIDATED)
        self.assertEqual(self.service.decline(self.reference, "conversation-a", proposal.proposal_ref), invalidated)
        self.assertEqual(self.snapshot.facts, proposal.snapshot.facts)

    def test_storage_failure_does_not_return_an_unsaved_preparation(self) -> None:
        storage = Mock(spec=CancellationProposalRepository)
        storage.save.side_effect = RuntimeError("synthetic-storage-failure")
        service = CancellationProposalService(self.sessions, storage, self.clock)
        with self.assertRaisesRegex(RuntimeError, "synthetic-storage-failure"):
            service.prepare(self.reference, self.snapshot, "conversation-a", self.requested_at, 48)

    def test_reference_collision_cannot_report_a_declined_proposal_as_ready(self) -> None:
        with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe", return_value="a" * 43):
            proposal = self.prepare().proposal
            declined = self.service.decline(self.reference, "conversation-a", proposal.proposal_ref)
            with self.assertRaises(CancellationProposalConflictError):
                self.prepare()
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref), declined)
