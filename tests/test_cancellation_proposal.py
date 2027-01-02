"""Deterministic proposal preparation without persistence or execution."""

import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from backend.domain.cancellation_eligibility import CancellationFacts, CancellationReason
from backend.domain.cancellation_proposal import (
    CancellationRevalidationReason as CheckReason,
    CancellationSnapshot,
    prepare_cancellation_proposal,
    revalidate_cancellation_proposal,
)
from backend.domain.session import Session


class TestCancellationProposal(unittest.TestCase):
    def setUp(self) -> None:
        self.requested_at = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
        self.prepared_at = self.requested_at + timedelta(seconds=20)
        self.session = Session("synthetic-session", "synthetic-customer", self.requested_at + timedelta(minutes=30))
        facts = CancellationFacts(
            order_status="PROCESSING", order_total_minor=129900, order_currency="MXN",
            payment_status="CAPTURED", payment_count=1, captured_minor=129900,
            payment_currency="MXN", refund_count=0, refunded_minor=0,
            eta_at=self.requested_at + timedelta(hours=72), eta_as_of=self.prepared_at,
            eta_quality="EXACT",
        )
        self.snapshot = CancellationSnapshot(
            session_id=self.session.session_id, customer_id=self.session.customer_id,
            order_id="synthetic-order", product="Synthetic headphones A",
            payment_id="synthetic-payment", original_method_ref="synthetic-original-method",
            facts=facts, order_version=7, delivery_version=12, payment_version=1,
            policy_version="cancel-v1",
        )
        self.conversation = "synthetic-conversation"

    def prepare(self, snapshot: CancellationSnapshot | None = None):
        return prepare_cancellation_proposal(
            snapshot if snapshot is not None else self.snapshot, self.session, self.conversation,
            self.requested_at, self.prepared_at, 48,
        )

    def test_eligible_proposal_captures_context_versions_amount_and_deadline(self) -> None:
        reference = "a" * 43
        with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe", return_value=reference) as generate:
            result = self.prepare()
        generate.assert_called_once_with(32)
        self.assertTrue(result.eligibility.eligible)
        proposal = result.proposal
        self.assertIsNotNone(proposal)
        self.assertEqual(proposal.proposal_ref, reference)
        self.assertEqual(proposal.action, "CANCEL_ORDER")
        self.assertEqual(proposal.conversation_id, self.conversation)
        self.assertEqual(proposal.snapshot, self.snapshot)
        self.assertEqual((proposal.snapshot.order_version, proposal.snapshot.delivery_version,
                          proposal.snapshot.payment_version, proposal.snapshot.policy_version), (7, 12, 1, "cancel-v1"))
        self.assertEqual(result.eligibility.refundable_minor, 129900)
        self.assertEqual(result.eligibility.currency, "MXN")
        self.assertEqual(proposal.snapshot.original_method_ref, "synthetic-original-method")
        self.assertEqual(proposal.requested_at, self.requested_at)
        self.assertEqual(proposal.deadline_at, self.requested_at + timedelta(hours=48))
        self.assertEqual(proposal.created_at, self.prepared_at)
        self.assertEqual(proposal.expires_at, self.prepared_at + timedelta(minutes=10))

    def test_proposal_expiration_never_exceeds_session_expiration(self) -> None:
        for remaining in (timedelta(minutes=3), timedelta(microseconds=1)):
            with self.subTest(remaining=remaining):
                session = replace(self.session, expires_at=self.prepared_at + remaining)
                result = prepare_cancellation_proposal(
                    self.snapshot, session, self.conversation, self.requested_at, self.prepared_at, 48,
                )
                self.assertEqual(result.proposal.expires_at, session.expires_at)

    def test_expired_session_is_rejected_at_the_boundary_without_allocating_reference(self) -> None:
        for expiry in (self.prepared_at, self.prepared_at - timedelta(microseconds=1)):
            with self.subTest(expiry=expiry):
                with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe") as generate:
                    with self.assertRaisesRegex(ValueError, "Session is unavailable"):
                        prepare_cancellation_proposal(
                            self.snapshot, replace(self.session, expires_at=expiry), self.conversation,
                            self.requested_at, self.prepared_at, 48,
                        )
                generate.assert_not_called()

    def test_session_and_customer_must_both_match(self) -> None:
        for changes in ({"session_id": "another-session"}, {"customer_id": "another-customer"}):
            with self.subTest(changes=changes):
                with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe") as generate:
                    with self.assertRaisesRegex(ValueError, "session scope"):
                        self.prepare(replace(self.snapshot, **changes))
                generate.assert_not_called()

    def test_denied_cases_return_the_eligibility_reason_without_a_proposal(self) -> None:
        cases = (
            ({"eta_at": self.requested_at + timedelta(hours=48)}, CancellationReason.CONDITION_NOT_MET),
            ({"eta_at": None}, CancellationReason.DELIVERY_UNKNOWN),
            ({"order_status": "SHIPPED"}, CancellationReason.ORDER_NOT_CANCELLABLE),
            ({"order_status": "CANCELLED"}, CancellationReason.ALREADY_CANCELLED),
            ({"captured_minor": 129899}, CancellationReason.PAYMENT_REVIEW),
            ({"refund_count": 1}, CancellationReason.EXISTING_REFUND),
            ({"eta_as_of": self.prepared_at - timedelta(minutes=5, microseconds=1)},
             CancellationReason.DELIVERY_STALE),
        )
        for changes, reason in cases:
            with self.subTest(reason=reason):
                snapshot = replace(self.snapshot, facts=replace(self.snapshot.facts, **changes))
                with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe") as generate:
                    result = self.prepare(snapshot)
                self.assertFalse(result.eligibility.eligible)
                self.assertEqual(result.eligibility.reason, reason)
                self.assertIsNone(result.proposal)
                generate.assert_not_called()

    def test_original_deadline_is_preserved_after_clarification(self) -> None:
        prepared_at = self.requested_at + timedelta(minutes=10)
        facts = replace(self.snapshot.facts, eta_as_of=prepared_at,
                        eta_at=self.requested_at + timedelta(hours=48, seconds=1))
        result = prepare_cancellation_proposal(
            replace(self.snapshot, facts=facts), self.session, self.conversation,
            self.requested_at, prepared_at, 48,
        )
        self.assertTrue(result.eligibility.eligible)
        self.assertEqual(result.proposal.deadline_at, self.requested_at + timedelta(hours=48))
        self.assertEqual(result.proposal.expires_at, prepared_at + timedelta(minutes=10))

    def test_non_48_hour_condition_is_preserved(self) -> None:
        facts = replace(self.snapshot.facts, eta_at=self.requested_at + timedelta(hours=24, seconds=1))
        result = prepare_cancellation_proposal(
            replace(self.snapshot, facts=facts), self.session, self.conversation,
            self.requested_at, self.prepared_at, 24,
        )
        self.assertEqual(result.proposal.threshold_hours, 24)
        self.assertEqual(result.proposal.deadline_at, self.requested_at + timedelta(hours=24))

    def test_all_stored_times_are_normalized_to_utc(self) -> None:
        local = timezone(timedelta(hours=-6))
        facts = replace(self.snapshot.facts, eta_at=self.snapshot.facts.eta_at.astimezone(local),
                        eta_as_of=self.snapshot.facts.eta_as_of.astimezone(local))
        result = prepare_cancellation_proposal(
            replace(self.snapshot, facts=facts), replace(self.session, expires_at=self.session.expires_at.astimezone(local)),
            self.conversation, self.requested_at.astimezone(local), self.prepared_at.astimezone(local), 48,
        )
        proposal = result.proposal
        for instant in (proposal.requested_at, proposal.created_at, proposal.deadline_at, proposal.expires_at,
                        proposal.snapshot.facts.eta_at, proposal.snapshot.facts.eta_as_of):
            self.assertIs(instant.tzinfo, timezone.utc)
        self.assertEqual(proposal.snapshot.facts.eta_at, self.snapshot.facts.eta_at)

    def test_proposal_lifetime_is_elapsed_time_across_daylight_saving_fallback(self) -> None:
        london = ZoneInfo("Europe/London")
        requested_at = datetime(2026, 10, 25, 1, 54, tzinfo=london, fold=0)
        prepared_at = datetime(2026, 10, 25, 1, 55, tzinfo=london, fold=0)
        expiry = datetime(2026, 10, 25, 1, 30, tzinfo=london, fold=1)
        facts = replace(self.snapshot.facts, eta_as_of=prepared_at,
                        eta_at=requested_at.astimezone(timezone.utc) + timedelta(hours=72))
        result = prepare_cancellation_proposal(
            replace(self.snapshot, facts=facts), replace(self.session, expires_at=expiry), self.conversation,
            requested_at, prepared_at, 48,
        )
        self.assertEqual(result.proposal.expires_at, datetime(2026, 10, 25, 1, 5, tzinfo=timezone.utc))

    def test_snapshot_is_frozen_and_does_not_change_with_replacement_source_data(self) -> None:
        result = self.prepare()
        original = result.proposal.snapshot
        updated = replace(self.snapshot, order_version=8,
                          facts=replace(self.snapshot.facts, order_status="SHIPPED"))
        self.assertEqual(original.order_version, 7)
        self.assertEqual(original.facts.order_status, "PROCESSING")
        self.assertEqual(updated.facts.order_status, "SHIPPED")
        with self.assertRaises(FrozenInstanceError):
            result.proposal.snapshot.order_version = 8

    def test_representations_omit_proposal_reference_and_internal_context(self) -> None:
        reference = "synthetic-proposal-reference"
        with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe", return_value=reference):
            result = self.prepare()
        private = (reference, self.session.session_id, self.session.customer_id, self.conversation,
                   self.snapshot.payment_id, self.snapshot.original_method_ref)
        for value in (result, result.proposal, result.proposal.snapshot):
            for secret in private:
                self.assertNotIn(secret, repr(value))

    def test_repeated_preparation_creates_unsaved_distinct_proposals(self) -> None:
        with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe", side_effect=("a" * 43, "b" * 43)):
            first, second = self.prepare(), self.prepare()
        self.assertNotEqual(first.proposal.proposal_ref, second.proposal.proposal_ref)
        self.assertEqual(first.proposal.snapshot, second.proposal.snapshot)
        self.assertEqual(self.snapshot.facts.order_status, "PROCESSING")
        self.assertEqual(self.snapshot.facts.refund_count, 0)

    def test_invalid_metadata_and_versions_are_rejected_without_allocating_reference(self) -> None:
        variants = []
        for name in ("session_id", "customer_id", "order_id", "product", "payment_id",
                     "original_method_ref", "policy_version"):
            variants.extend({name: value} for value in ("", " ", None, 1))
        for name in ("order_version", "delivery_version", "payment_version"):
            variants.extend({name: value} for value in (-1, True, False, 1.5, "1", None))
        for changes in variants:
            with self.subTest(changes=changes):
                with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe") as generate:
                    with self.assertRaises(ValueError):
                        self.prepare(replace(self.snapshot, **changes))
                generate.assert_not_called()
        result = self.prepare(replace(self.snapshot, order_version=0, delivery_version=0, payment_version=0))
        self.assertTrue(result.eligibility.eligible)

    def test_invalid_context_timestamps_and_threshold_are_rejected(self) -> None:
        variants = (
            {"snapshot": None}, {"session": None}, {"conversation_id": ""},
            {"requested_at": self.requested_at.replace(tzinfo=None)},
            {"prepared_at": self.prepared_at.replace(tzinfo=None)},
            {"session": replace(self.session, expires_at=self.session.expires_at.replace(tzinfo=None))},
            {"session": replace(self.session, session_id="")},
            {"session": replace(self.session, customer_id="")},
            {"prepared_at": self.requested_at - timedelta(seconds=1)}, {"threshold_hours": True},
            {"threshold_hours": 0}, {"threshold_hours": 721},
            {"snapshot": replace(self.snapshot, facts=replace(self.snapshot.facts, eta_at=None,
                                                             eta_as_of=self.prepared_at.replace(tzinfo=None)))},
        )
        for changes in variants:
            with self.subTest(fields=tuple(changes)):
                arguments = dict(snapshot=self.snapshot, session=self.session, conversation_id=self.conversation,
                                 requested_at=self.requested_at, prepared_at=self.prepared_at, threshold_hours=48)
                arguments.update(changes)
                with patch("backend.domain.cancellation_proposal.secrets.token_urlsafe") as generate:
                    with self.assertRaises(ValueError):
                        prepare_cancellation_proposal(**arguments)
                generate.assert_not_called()

    def test_revalidation_of_unchanged_facts_is_preliminary_and_keeps_the_snapshot(self) -> None:
        proposal = self.prepare().proposal
        result = revalidate_cancellation_proposal(proposal, self.snapshot, self.prepared_at)
        self.assertTrue(result.valid)
        self.assertEqual(result.reason, CheckReason.VALID)
        self.assertEqual(result.eligibility.refundable_minor, 129900)
        self.assertIsNone(result.proposal_version)
        self.assertEqual(proposal.snapshot, self.snapshot)

    def test_revalidation_rejects_every_changed_record_or_policy_version(self) -> None:
        proposal = self.prepare().proposal
        for changes in ({"order_version": 8}, {"delivery_version": 13}, {"payment_version": 2},
                        {"policy_version": "cancel-v2"}):
            with self.subTest(changes=changes):
                result = revalidate_cancellation_proposal(proposal, replace(self.snapshot, **changes), self.prepared_at)
                self.assertEqual(result.reason, CheckReason.STALE_PROPOSAL)
                self.assertFalse(result.valid)
                self.assertIsNone(result.eligibility)

    def test_revalidation_rejects_changed_facts_even_if_versions_were_not_advanced(self) -> None:
        proposal = self.prepare().proposal
        variants = (
            replace(self.snapshot, payment_id="synthetic-new-payment"),
            replace(self.snapshot, original_method_ref="synthetic-new-method"),
            replace(self.snapshot, product="Synthetic replacement item"),
            replace(self.snapshot, facts=replace(self.snapshot.facts, captured_minor=129901, order_total_minor=129901)),
            replace(self.snapshot, facts=replace(self.snapshot.facts, eta_at=self.snapshot.facts.eta_at + timedelta(hours=1))),
        )
        for current in variants:
            with self.subTest(payment=current.payment_id, product=current.product):
                result = revalidate_cancellation_proposal(proposal, current, self.prepared_at)
                self.assertEqual(result.reason, CheckReason.STALE_PROPOSAL)
                self.assertIsNone(result.eligibility)

    def test_revalidation_accepts_only_a_fresh_observation_of_the_same_eta(self) -> None:
        proposal = self.prepare().proposal
        checked_at = self.prepared_at + timedelta(minutes=4)
        current = replace(self.snapshot, facts=replace(self.snapshot.facts, eta_as_of=checked_at))
        self.assertTrue(revalidate_cancellation_proposal(proposal, current, checked_at).valid)
        stale_time = self.prepared_at + timedelta(minutes=5, microseconds=1)
        stale = revalidate_cancellation_proposal(proposal, self.snapshot, stale_time)
        self.assertEqual(stale.reason, CheckReason.NOT_ELIGIBLE)
        self.assertEqual(stale.eligibility.reason, CancellationReason.DELIVERY_STALE)

    def test_revalidation_reports_current_business_reasons_without_a_refund_amount(self) -> None:
        proposal = self.prepare().proposal
        for changes, reason in (
            ({"order_status": "SHIPPED"}, CancellationReason.ORDER_NOT_CANCELLABLE),
            ({"eta_at": self.requested_at + timedelta(hours=48)}, CancellationReason.CONDITION_NOT_MET),
            ({"eta_at": None}, CancellationReason.DELIVERY_UNKNOWN),
            ({"captured_minor": 129899}, CancellationReason.PAYMENT_REVIEW),
            ({"refund_count": 1}, CancellationReason.EXISTING_REFUND),
        ):
            with self.subTest(reason=reason):
                current = replace(self.snapshot, facts=replace(self.snapshot.facts, **changes))
                result = revalidate_cancellation_proposal(proposal, current, self.prepared_at)
                self.assertEqual(result.reason, CheckReason.NOT_ELIGIBLE)
                self.assertEqual(result.eligibility.reason, reason)
                self.assertIsNone(result.eligibility.refundable_minor)

    def test_revalidation_enforces_the_expiration_boundary(self) -> None:
        proposal = self.prepare().proposal
        before = proposal.expires_at - timedelta(microseconds=1)
        current = replace(self.snapshot, facts=replace(self.snapshot.facts, eta_as_of=before))
        self.assertTrue(revalidate_cancellation_proposal(proposal, current, before).valid)
        expired = revalidate_cancellation_proposal(proposal, current, proposal.expires_at)
        self.assertEqual(expired.reason, CheckReason.EXPIRED)
        self.assertIsNone(expired.eligibility)

    def test_revalidation_keeps_the_original_condition_after_a_pause(self) -> None:
        snapshot = replace(self.snapshot, facts=replace(self.snapshot.facts,
                           eta_at=self.requested_at + timedelta(hours=48, seconds=1)))
        proposal = self.prepare(snapshot).proposal
        checked_at = self.prepared_at + timedelta(minutes=4)
        current = replace(snapshot, facts=replace(snapshot.facts, eta_as_of=checked_at))
        self.assertTrue(revalidate_cancellation_proposal(proposal, current, checked_at).valid)
        self.assertEqual(proposal.deadline_at, self.requested_at + timedelta(hours=48))

    def test_revalidation_compares_equivalent_utc_instants(self) -> None:
        proposal = self.prepare().proposal
        offset = timezone(timedelta(hours=-6))
        current = replace(self.snapshot, facts=replace(self.snapshot.facts,
                          eta_at=self.snapshot.facts.eta_at.astimezone(offset),
                          eta_as_of=self.snapshot.facts.eta_as_of.astimezone(offset)))
        self.assertTrue(revalidate_cancellation_proposal(proposal, current, self.prepared_at.astimezone(offset)).valid)

    def test_revalidation_rejects_unrelated_scopes_and_malformed_inputs(self) -> None:
        proposal = self.prepare().proposal
        for changes in ({"session_id": "other-session"}, {"customer_id": "other-customer"},
                        {"order_id": "other-order"}, {"order_version": True}, {"facts": None}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    revalidate_cancellation_proposal(proposal, replace(self.snapshot, **changes), self.prepared_at)
        variants = (
            (None, self.prepared_at),
            (replace(proposal, deadline_at=proposal.deadline_at + timedelta(seconds=1)), self.prepared_at),
            (replace(proposal, threshold_hours=True), self.prepared_at),
            (proposal, self.prepared_at.replace(tzinfo=None)),
            (proposal, self.prepared_at - timedelta(microseconds=1)),
        )
        for candidate, checked in variants:
            with self.subTest(candidate=candidate, checked=checked):
                with self.assertRaises(ValueError):
                    revalidate_cancellation_proposal(candidate, self.snapshot, checked)
