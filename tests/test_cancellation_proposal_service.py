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
from backend.cancellation_snapshot_repository import (
    CancellationSnapshotRepository,
    InMemoryCancellationSnapshotRepository,
)
from backend.domain.cancellation_eligibility import CancellationFacts, CancellationReason
from backend.domain.cancellation_proposal import (
    CancellationRevalidationReason as CheckReason,
    CancellationSnapshot,
    revalidate_cancellation_proposal,
)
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
        facts = CancellationFacts("PROCESSING", 129900, "MXN", "CAPTURED", 1, 129900, "MXN", 0, 0,
                                  self.requested_at + timedelta(hours=72), self.requested_at, "EXACT")
        self.snapshot = CancellationSnapshot("session-a", "customer-a", "synthetic-order", "Synthetic headphones",
                                             "synthetic-payment", "synthetic-method", facts, 7, 12, 1, "cancel-v1")
        self.snapshots = InMemoryCancellationSnapshotRepository([self.snapshot])
        self.service = CancellationProposalService(self.sessions, self.proposals, self.clock, self.snapshots)

    def prepare(self, snapshot: CancellationSnapshot | None = None):
        self.snapshots.put_snapshot(snapshot if snapshot is not None else self.snapshot)
        return self.service.prepare(self.reference, self.snapshot.order_id, "conversation-a", self.requested_at, 48)

    def revalidate(self, reference, conversation, proposal_ref, snapshot=None):
        """Update trusted backend fixture data before the service reads it."""
        if snapshot is not None:
            self.snapshots.put_snapshot(snapshot)
        return self.service.revalidate(reference, conversation, proposal_ref)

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
        snapshots = Mock(spec=CancellationSnapshotRepository)
        service = CancellationProposalService(self.sessions, storage, self.clock, snapshots)
        for reference, instant in (("synthetic-unknown-reference", self.requested_at),
                                   (self.reference, self.requested_at + timedelta(minutes=30))):
            self.clock.instant = instant
            operations = (
                lambda: service.prepare(reference, self.snapshot.order_id, "conversation-a", self.requested_at, 48),
                lambda: service.get(reference, "conversation-a", "synthetic-proposal"),
                lambda: service.decline(reference, "conversation-a", "synthetic-proposal"),
                lambda: service.invalidate_current(reference, "conversation-a"),
                lambda: service.revalidate(reference, "conversation-a", "synthetic-proposal"),
            )
            for operation in operations:
                with self.assertRaises(InvalidSessionError):
                    operation()
        self.assertEqual(storage.mock_calls, [])
        self.assertEqual(snapshots.mock_calls, [])

    def test_scope_mismatch_in_snapshot_is_rejected_before_saving(self) -> None:
        storage = Mock(spec=CancellationProposalRepository)
        snapshots = Mock(spec=CancellationSnapshotRepository)
        snapshots.get_snapshot.return_value = replace(self.snapshot, session_id="session-b")
        service = CancellationProposalService(self.sessions, storage, self.clock, snapshots)
        with self.assertRaises(ValueError):
            service.prepare(self.reference, self.snapshot.order_id,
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
        service = CancellationProposalService(self.sessions, storage, self.clock, self.snapshots)
        with self.assertRaisesRegex(RuntimeError, "synthetic-storage-failure"):
            service.prepare(self.reference, self.snapshot.order_id, "conversation-a", self.requested_at, 48)

    def test_reference_collision_cannot_report_a_declined_proposal_as_ready(self) -> None:
        with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe", return_value="a" * 43):
            proposal = self.prepare().proposal
            declined = self.service.decline(self.reference, "conversation-a", proposal.proposal_ref)
            with self.assertRaises(CancellationProposalConflictError):
                self.prepare()
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref), declined)

    def test_revalidation_of_open_proposal_returns_the_observed_record_version(self) -> None:
        proposal = self.prepare().proposal
        result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, self.snapshot)
        self.assertTrue(result.valid)
        self.assertEqual(result.proposal_version, 1)
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state, State.OPEN)

    def test_revalidation_of_changed_eta_invalidates_only_the_addressed_proposal(self) -> None:
        proposal = self.prepare().proposal
        current = replace(self.snapshot, facts=replace(self.snapshot.facts,
                          eta_at=self.snapshot.facts.eta_at + timedelta(hours=1)))
        result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, current)
        self.assertEqual((result.reason, result.proposal_version), (CheckReason.STALE_PROPOSAL, 2))
        self.assertIsNone(result.eligibility)
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state,
                         State.INVALIDATED)
        self.assertEqual(self.snapshot.facts.order_status, "PROCESSING")
        self.assertEqual(self.snapshot.facts.refund_count, 0)

    def test_revalidation_reports_shipping_and_keeps_the_original_order_unchanged(self) -> None:
        proposal = self.prepare().proposal
        current = replace(self.snapshot, facts=replace(self.snapshot.facts, order_status="SHIPPED"))
        result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, current)
        self.assertEqual(result.reason, CheckReason.NOT_ELIGIBLE)
        self.assertEqual(result.eligibility.reason, CancellationReason.ORDER_NOT_CANCELLABLE)
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state,
                         State.INVALIDATED)
        self.assertEqual(self.snapshot.facts.order_status, "PROCESSING")

    def test_revalidation_skips_current_facts_for_missing_or_closed_proposals(self) -> None:
        proposal = self.prepare().proposal
        with patch("backend.cancellation_proposal_service.revalidate_cancellation_proposal") as check:
            for reference, conversation, proposal_ref in (
                (self.other_reference, "conversation-a", proposal.proposal_ref),
                (self.reference, "conversation-b", proposal.proposal_ref),
                (self.reference, "conversation-a", "synthetic-missing-reference"),
            ):
                result = self.revalidate(reference, conversation, proposal_ref, self.snapshot)
                self.assertEqual(result.reason, CheckReason.NOT_FOUND)
            self.service.decline(self.reference, "conversation-a", proposal.proposal_ref)
            declined = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, self.snapshot)
            self.assertEqual(declined.reason, CheckReason.NOT_OPEN)
            self.assertEqual(declined.proposal_version, 2)
            check.assert_not_called()

    def test_revalidation_rejects_expiration_without_evaluating_the_snapshot(self) -> None:
        proposal = self.prepare().proposal
        self.clock.instant = proposal.expires_at
        with patch("backend.cancellation_proposal_service.revalidate_cancellation_proposal") as check:
            result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, self.snapshot)
        self.assertEqual(result.reason, CheckReason.EXPIRED)
        self.assertEqual(result.proposal_version, 2)
        check.assert_not_called()

    def test_refreshing_observation_without_semantic_change_keeps_proposal_open(self) -> None:
        proposal = self.prepare().proposal
        self.clock.instant += timedelta(minutes=4)
        current = replace(self.snapshot, facts=replace(self.snapshot.facts, eta_as_of=self.clock.now()))
        result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, current)
        self.assertTrue(result.valid)
        self.assertEqual(result.proposal_version, 1)

    def test_decline_during_revalidation_prevents_a_valid_result(self) -> None:
        proposal = self.prepare().proposal

        def check_and_decline(candidate, snapshot, checked_at):
            result = revalidate_cancellation_proposal(candidate, snapshot, checked_at)
            self.service.decline(self.reference, "conversation-a", proposal.proposal_ref)
            return result

        with patch("backend.cancellation_proposal_service.revalidate_cancellation_proposal", side_effect=check_and_decline):
            result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, self.snapshot)
        self.assertEqual(result.reason, CheckReason.NOT_OPEN)
        self.assertFalse(result.valid)

    def test_expiration_during_revalidation_prevents_a_valid_result(self) -> None:
        proposal = self.prepare().proposal

        def check_and_expire(candidate, snapshot, checked_at):
            result = revalidate_cancellation_proposal(candidate, snapshot, checked_at)
            self.clock.instant = candidate.expires_at
            return result

        with patch("backend.cancellation_proposal_service.revalidate_cancellation_proposal", side_effect=check_and_expire):
            result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, self.snapshot)
        self.assertEqual(result.reason, CheckReason.EXPIRED)
        self.assertEqual(result.proposal_version, 2)

    def test_late_stale_check_does_not_invalidate_a_new_proposal(self) -> None:
        proposal = self.prepare().proposal
        current = replace(self.snapshot, delivery_version=13)
        replacements = []

        def check_and_replace(candidate, snapshot, checked_at):
            result = revalidate_cancellation_proposal(candidate, snapshot, checked_at)
            replacements.append(self.prepare(current).proposal)
            return result

        with patch("backend.cancellation_proposal_service.revalidate_cancellation_proposal", side_effect=check_and_replace):
            result = self.revalidate(self.reference, "conversation-a", proposal.proposal_ref, current)
        self.assertEqual(result.reason, CheckReason.NOT_OPEN)
        self.assertEqual(self.service.get(self.reference, "conversation-a", replacements[0].proposal_ref).state,
                         State.OPEN)

    def test_revalidation_rejects_unrelated_or_malformed_snapshot_without_closing_proposal(self) -> None:
        proposal = self.prepare().proposal
        snapshots = Mock(spec=CancellationSnapshotRepository)
        service = CancellationProposalService(self.sessions, self.proposals, self.clock, snapshots)
        for current in (replace(self.snapshot, order_id="synthetic-other-order"),
                        replace(self.snapshot, facts=replace(self.snapshot.facts, captured_minor=True))):
            snapshots.get_snapshot.return_value = current
            with self.assertRaises(ValueError):
                service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state, State.OPEN)

    def test_invalidation_failure_is_not_reported_as_a_valid_proposal(self) -> None:
        proposal = self.prepare().proposal
        stored = self.service.get(self.reference, "conversation-a", proposal.proposal_ref)
        storage = Mock(spec=CancellationProposalRepository)
        storage.get.return_value = stored
        storage.invalidate.side_effect = RuntimeError("synthetic-storage-failure")
        service = CancellationProposalService(self.sessions, storage, self.clock, self.snapshots)
        self.snapshots.put_snapshot(replace(self.snapshot, delivery_version=13))
        with self.assertRaisesRegex(RuntimeError, "synthetic-storage-failure"):
            service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)

    def test_revalidation_rejects_malformed_or_foreign_storage_results(self) -> None:
        proposal = self.prepare().proposal
        stored = self.service.get(self.reference, "conversation-a", proposal.proposal_ref)
        storage = Mock(spec=CancellationProposalRepository)
        service = CancellationProposalService(self.sessions, storage, self.clock, self.snapshots)
        for record in (replace(stored, version=True), replace(stored, version=0), replace(stored, state="OPEN"),
                       replace(stored, proposal=replace(proposal, conversation_id="other-conversation"))):
            storage.get.return_value = record
            with self.assertRaises(ValueError):
                service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)
        storage.invalidate.assert_not_called()

    def test_revalidation_rejects_inconsistent_invalidation_results(self) -> None:
        proposal = self.prepare().proposal
        stored = self.service.get(self.reference, "conversation-a", proposal.proposal_ref)
        storage = Mock(spec=CancellationProposalRepository)
        storage.get.return_value = stored
        service = CancellationProposalService(self.sessions, storage, self.clock, self.snapshots)
        self.snapshots.put_snapshot(replace(self.snapshot, delivery_version=13))
        for state, version in ((State.OPEN, 2), (State.INVALIDATED, 1), (State.INVALIDATED, 2.0)):
            storage.invalidate.return_value = replace(stored, state=state, version=version)
            with self.assertRaises(ValueError):
                service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)
        storage.invalidate.return_value = None
        with self.assertRaises(CancellationProposalConflictError):
            service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)

    def test_service_reads_snapshot_using_only_the_authenticated_scope(self) -> None:
        with patch.object(self.snapshots, "get_snapshot", wraps=self.snapshots.get_snapshot) as read:
            proposal = self.service.prepare(self.reference, self.snapshot.order_id, "conversation-a",
                                            self.requested_at, 48).proposal
        read.assert_called_once_with("session-a", "customer-a", "synthetic-order")
        with patch.object(self.snapshots, "get_snapshot", wraps=self.snapshots.get_snapshot) as read:
            result = self.service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)
        read.assert_called_once_with("session-a", "customer-a", proposal.snapshot.order_id)
        self.assertTrue(result.valid)

    def test_missing_or_foreign_order_does_not_prepare_a_proposal(self) -> None:
        proposal = self.prepare().proposal
        for reference, order_id in ((self.reference, "synthetic-missing-order"),
                                    (self.other_reference, self.snapshot.order_id)):
            self.assertIsNone(self.service.prepare(reference, order_id, "conversation-a", self.requested_at, 48))
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state,
                         State.INVALIDATED)

    def test_missing_order_during_revalidation_closes_the_stored_proposal(self) -> None:
        proposal = self.prepare().proposal
        service = CancellationProposalService(self.sessions, self.proposals, self.clock,
                                               InMemoryCancellationSnapshotRepository())
        result = service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)
        self.assertEqual(result.reason, CheckReason.NOT_FOUND)
        self.assertEqual(result.proposal_version, 2)
        self.assertEqual(self.service.get(self.reference, "conversation-a", proposal.proposal_ref).state,
                         State.INVALIDATED)

    def test_snapshot_failure_is_not_treated_as_a_missing_order(self) -> None:
        snapshots = Mock(spec=CancellationSnapshotRepository)
        snapshots.get_snapshot.side_effect = RuntimeError("synthetic-source-failure")
        storage = Mock(spec=CancellationProposalRepository)
        service = CancellationProposalService(self.sessions, storage, self.clock, snapshots)
        with self.assertRaisesRegex(RuntimeError, "synthetic-source-failure"):
            service.prepare(self.reference, self.snapshot.order_id, "conversation-a", self.requested_at, 48)
        self.assertEqual(storage.mock_calls, [])
        proposal = self.prepare().proposal
        service = CancellationProposalService(self.sessions, self.proposals, self.clock, snapshots)
        with self.assertRaisesRegex(RuntimeError, "synthetic-source-failure"):
            service.revalidate(self.reference, "conversation-a", proposal.proposal_ref)
        stored = self.service.get(self.reference, "conversation-a", proposal.proposal_ref)
        self.assertEqual((stored.state, stored.version), (State.OPEN, 1))

    def test_closed_proposal_does_not_read_snapshot_storage(self) -> None:
        proposal = self.prepare().proposal
        self.service.decline(self.reference, "conversation-a", proposal.proposal_ref)
        snapshots = Mock(spec=CancellationSnapshotRepository)
        service = CancellationProposalService(self.sessions, self.proposals, self.clock, snapshots)
        self.assertEqual(service.revalidate(self.reference, "conversation-a", proposal.proposal_ref).reason,
                         CheckReason.NOT_OPEN)
        self.assertEqual(snapshots.mock_calls, [])
