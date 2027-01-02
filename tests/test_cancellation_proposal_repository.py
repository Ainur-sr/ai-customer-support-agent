"""Local lifecycle, scoped access, retries, and concurrent proposal replacement."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import patch

from backend.cancellation_proposal_repository import (
    CancellationProposalConflictError,
    CancellationProposalState as State,
    InMemoryCancellationProposalRepository,
)
from backend.domain.cancellation_eligibility import CancellationFacts
from backend.domain.cancellation_proposal import CancellationSnapshot, prepare_cancellation_proposal
from backend.domain.session import Session


class FixedClock:
    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


class TestCancellationProposalRepository(unittest.TestCase):
    def setUp(self) -> None:
        self.requested_at = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        self.clock = FixedClock(self.requested_at)
        self.repository = InMemoryCancellationProposalRepository(self.clock)
        self.session = Session("session-a", "customer-a", self.requested_at + timedelta(minutes=30))
        self.facts = CancellationFacts(
            "PROCESSING", 129900, "MXN", "CAPTURED", 1, 129900, "MXN", 0, 0,
            self.requested_at + timedelta(hours=72), self.requested_at, "EXACT",
        )

    def proposal(self, reference: str, conversation: str = "conversation-a", session: Session | None = None):
        session = session if session is not None else self.session
        snapshot = CancellationSnapshot(
            session.session_id, session.customer_id, "synthetic-order", "Synthetic headphones",
            "synthetic-payment", "synthetic-original-method", replace(self.facts, eta_as_of=self.clock.now()),
            7, 12, 1, "cancel-v1",
        )
        with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe", return_value=reference):
            return prepare_cancellation_proposal(
                snapshot, session, conversation, self.requested_at, self.clock.now(), 48,
            ).proposal

    def get(self, proposal):
        return self.repository.get(proposal.snapshot.session_id, proposal.snapshot.customer_id,
                                   proposal.conversation_id, proposal.proposal_ref)

    def decline(self, proposal):
        return self.repository.decline(proposal.snapshot.session_id, proposal.snapshot.customer_id,
                                       proposal.conversation_id, proposal.proposal_ref)

    def test_save_read_and_identical_retry_preserve_the_open_record(self) -> None:
        proposal = self.proposal("synthetic-first-reference")
        saved = self.repository.save(proposal)
        self.assertEqual(saved.proposal, proposal)
        self.assertEqual((saved.state, saved.version), (State.OPEN, 1))
        self.assertEqual(self.get(proposal), saved)
        self.assertEqual(self.repository.save(proposal), saved)
        for private in (proposal.proposal_ref, proposal.snapshot.session_id, proposal.snapshot.customer_id):
            self.assertNotIn(private, repr(saved))

    def test_replacement_invalidates_only_the_same_scoped_conversation(self) -> None:
        first = self.proposal("synthetic-first-reference")
        other_chat = self.proposal("synthetic-other-chat-reference", "conversation-b")
        same_customer = replace(self.session, session_id="session-b")
        other_session = self.proposal("synthetic-other-session-reference", session=same_customer)
        other_customer = self.proposal("synthetic-other-customer-reference",
                                       session=replace(self.session, customer_id="customer-b"))
        for proposal in (first, other_chat, other_session, other_customer):
            self.repository.save(proposal)
        replacement = self.proposal("synthetic-replacement-reference")
        self.repository.save(replacement)
        self.assertEqual((self.get(first).state, self.get(first).version), (State.INVALIDATED, 2))
        for proposal in (replacement, other_chat, other_session, other_customer):
            self.assertEqual(self.get(proposal).state, State.OPEN)

    def test_decline_is_terminal_and_repeated_decline_or_save_cannot_reopen_it(self) -> None:
        proposal = self.proposal("synthetic-decline-reference")
        self.repository.save(proposal)
        declined = self.decline(proposal)
        self.assertEqual((declined.state, declined.version), (State.DECLINED, 2))
        self.assertEqual(self.decline(proposal), declined)
        self.assertEqual(self.repository.save(proposal), declined)
        self.clock.instant += timedelta(minutes=11)
        self.assertEqual(self.get(proposal), declined)
        self.assertEqual(proposal.snapshot.facts.order_status, "PROCESSING")
        self.assertEqual(proposal.snapshot.facts.refund_count, 0)

    def test_expiration_is_enforced_at_the_exact_boundary_and_is_terminal(self) -> None:
        proposal = self.proposal("synthetic-expiration-reference")
        self.repository.save(proposal)
        self.clock.instant = proposal.expires_at - timedelta(microseconds=1)
        self.assertEqual(self.get(proposal).state, State.OPEN)
        self.clock.instant = proposal.expires_at
        expired = self.get(proposal)
        self.assertEqual((expired.state, expired.version), (State.EXPIRED, 2))
        self.assertEqual(self.decline(proposal), expired)
        self.assertEqual(self.repository.save(proposal), expired)

    def test_replacement_preserves_the_expired_reason(self) -> None:
        first = self.proposal("synthetic-first-reference")
        self.repository.save(first)
        self.clock.instant = first.expires_at
        replacement = self.proposal("synthetic-replacement-reference")
        self.repository.save(replacement)
        self.assertEqual(self.get(first).state, State.EXPIRED)
        self.assertEqual(self.get(replacement).state, State.OPEN)

    def test_foreign_missing_and_wrong_conversation_lookups_cannot_change_a_record(self) -> None:
        proposal = self.proposal("synthetic-private-reference")
        saved = self.repository.save(proposal)
        contexts = (
            ("session-b", "customer-a", "conversation-a", proposal.proposal_ref),
            ("session-a", "customer-b", "conversation-a", proposal.proposal_ref),
            ("session-a", "customer-a", "conversation-b", proposal.proposal_ref),
            ("session-a", "customer-a", "conversation-a", "synthetic-missing-reference"),
        )
        for context in contexts:
            with self.subTest(context=context):
                self.assertIsNone(self.repository.get(*context))
                self.assertIsNone(self.repository.decline(*context))
        self.assertEqual(self.get(proposal), saved)

    def test_reference_reuse_with_changed_data_fails_without_invalidating_the_current_proposal(self) -> None:
        first = self.proposal("synthetic-first-reference")
        self.repository.save(first)
        current = self.proposal("synthetic-current-reference")
        self.repository.save(current)
        changed = replace(first, conversation_id="another-conversation")
        with self.assertRaises(CancellationProposalConflictError):
            self.repository.save(changed)
        self.assertEqual(self.get(current).state, State.OPEN)
        self.assertEqual(self.get(first).state, State.INVALIDATED)
        self.assertEqual(self.repository.save(first).state, State.INVALIDATED)
        self.assertEqual(self.get(current).state, State.OPEN)

    def test_expired_or_future_new_proposal_does_not_replace_an_active_one(self) -> None:
        old = self.proposal("synthetic-expired-reference")
        self.clock.instant += timedelta(minutes=11)
        current = self.proposal("synthetic-current-reference")
        self.repository.save(current)
        with self.assertRaises(ValueError):
            self.repository.save(old)
        future = replace(current, proposal_ref="synthetic-future-reference",
                         created_at=self.clock.now() + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            self.repository.save(future)
        self.assertEqual(self.get(current).state, State.OPEN)

    def test_invalidation_is_scoped_and_does_not_reactivate_terminal_records(self) -> None:
        proposal = self.proposal("synthetic-invalidate-reference")
        self.repository.save(proposal)
        self.assertIsNone(self.repository.invalidate_active("session-b", "customer-a", "conversation-a"))
        invalidated = self.repository.invalidate_active("session-a", "customer-a", "conversation-a")
        self.assertEqual((invalidated.state, invalidated.version), (State.INVALIDATED, 2))
        self.assertIsNone(self.repository.invalidate_active("session-a", "customer-a", "conversation-a"))
        self.assertEqual(self.decline(proposal), invalidated)
        self.assertEqual(self.repository.save(proposal), invalidated)

    def test_invalid_context_lifetime_and_clock_do_not_change_active_records(self) -> None:
        proposal = self.proposal("synthetic-validation-reference")
        self.repository.save(proposal)
        for changes in ({"proposal_ref": ""}, {"conversation_id": ""}, {"snapshot": None},
                        {"created_at": self.clock.now().replace(tzinfo=None)},
                        {"expires_at": self.clock.now()},
                        {"expires_at": self.clock.now() + timedelta(minutes=11)}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    self.repository.save(replace(proposal, **changes))
        with self.assertRaises(ValueError):
            self.repository.get("", "customer-a", "conversation-a", proposal.proposal_ref)
        self.clock.instant = self.clock.now().replace(tzinfo=None)
        with self.assertRaises(ValueError):
            self.get(proposal)
        self.clock.instant = self.requested_at
        self.assertEqual(self.get(proposal).state, State.OPEN)

    def test_concurrent_replacements_leave_exactly_one_open_proposal(self) -> None:
        first, second = self.proposal("synthetic-first-reference"), self.proposal("synthetic-second-reference")
        barrier = Barrier(2)

        def save(proposal):
            barrier.wait(timeout=5)
            return self.repository.save(proposal)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(save, proposal) for proposal in (first, second)]
            for future in futures:
                future.result(timeout=5)
        states = [self.get(proposal).state for proposal in (first, second)]
        self.assertCountEqual(states, [State.OPEN, State.INVALIDATED])

    def test_decline_racing_with_replacement_cannot_close_the_new_proposal(self) -> None:
        first, replacement = self.proposal("synthetic-first-reference"), self.proposal("synthetic-new-reference")
        self.repository.save(first)
        barrier = Barrier(2)

        def decline():
            barrier.wait(timeout=5)
            return self.decline(first)

        def save():
            barrier.wait(timeout=5)
            return self.repository.save(replacement)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(decline), executor.submit(save)]
            for future in futures:
                future.result(timeout=5)
        self.assertIn(self.get(first).state, (State.DECLINED, State.INVALIDATED))
        self.assertEqual(self.get(replacement).state, State.OPEN)

    def test_targeted_invalidation_requires_the_open_record_version(self) -> None:
        proposal = self.proposal("synthetic-targeted-reference")
        self.repository.save(proposal)
        with self.assertRaises(CancellationProposalConflictError):
            self.repository.invalidate("session-a", "customer-a", "conversation-a", proposal.proposal_ref, 2)
        self.assertEqual(self.get(proposal).state, State.OPEN)
        closed = self.repository.invalidate("session-a", "customer-a", "conversation-a", proposal.proposal_ref, 1)
        self.assertEqual((closed.state, closed.version), (State.INVALIDATED, 2))
        with self.assertRaises(CancellationProposalConflictError):
            self.repository.invalidate("session-a", "customer-a", "conversation-a", proposal.proposal_ref, 1)
        self.assertEqual(self.repository.save(proposal), closed)

    def test_targeted_invalidation_cannot_close_a_replacement(self) -> None:
        old = self.proposal("synthetic-old-reference")
        self.repository.save(old)
        new = self.proposal("synthetic-new-reference")
        self.repository.save(new)
        with self.assertRaises(CancellationProposalConflictError):
            self.repository.invalidate("session-a", "customer-a", "conversation-a", old.proposal_ref, 1)
        self.assertEqual(self.get(new).state, State.OPEN)

    def test_targeted_invalidation_is_scoped_and_validates_the_expected_version(self) -> None:
        proposal = self.proposal("synthetic-targeted-reference")
        self.repository.save(proposal)
        for context in (("session-b", "customer-a", "conversation-a", proposal.proposal_ref),
                        ("session-a", "customer-b", "conversation-a", proposal.proposal_ref),
                        ("session-a", "customer-a", "conversation-b", proposal.proposal_ref),
                        ("session-a", "customer-a", "conversation-a", "synthetic-missing-reference")):
            self.assertIsNone(self.repository.invalidate(*context, expected_version=1))
        for version in (0, -1, True, False, 1.5, "1", None):
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    self.repository.invalidate("session-a", "customer-a", "conversation-a",
                                               proposal.proposal_ref, version)
        self.assertEqual(self.get(proposal).state, State.OPEN)

    def test_targeted_invalidation_observes_expiration_before_any_transition(self) -> None:
        proposal = self.proposal("synthetic-expiring-reference")
        self.repository.save(proposal)
        self.clock.instant = proposal.expires_at
        with self.assertRaises(CancellationProposalConflictError):
            self.repository.invalidate("session-a", "customer-a", "conversation-a", proposal.proposal_ref, 1)
        self.assertEqual((self.get(proposal).state, self.get(proposal).version), (State.EXPIRED, 2))
