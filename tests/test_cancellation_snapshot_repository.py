"""Validate current synthetic snapshots without inventing backend facts."""

import unittest
from dataclasses import replace
from datetime import timedelta

from backend.cancellation_snapshot_repository import InMemoryCancellationSnapshotRepository
from tests.cancellation_snapshot_fixtures import CUSTOMER_ID, ORDER_ID, SESSION_ID, snapshot


class TestCancellationSnapshotRepository(unittest.TestCase):
    def test_lookup_and_replacement_are_scoped_and_leave_existing_objects_unchanged(self) -> None:
        original = snapshot()
        repository = InMemoryCancellationSnapshotRepository([original])
        self.assertEqual(repository.get_snapshot(SESSION_ID, CUSTOMER_ID, ORDER_ID), original)
        updated = replace(original, order_version=8, facts=replace(original.facts, order_status="SHIPPED"))
        repository.put_snapshot(updated)
        self.assertEqual(repository.get_snapshot(SESSION_ID, CUSTOMER_ID, ORDER_ID), updated)
        self.assertEqual(original.facts.order_status, "PROCESSING")

    def test_same_order_id_in_different_scopes_is_not_shared(self) -> None:
        first = snapshot()
        other = replace(first, session_id="session-b", payment_id="synthetic-other-payment")
        repository = InMemoryCancellationSnapshotRepository([first, other])
        self.assertEqual(repository.get_snapshot("session-b", CUSTOMER_ID, ORDER_ID), other)
        for key in ((SESSION_ID, "customer-b", ORDER_ID), (SESSION_ID, CUSTOMER_ID, "missing-order")):
            self.assertIsNone(repository.get_snapshot(*key))

    def test_malformed_snapshots_are_rejected_but_unknown_eta_and_stale_observation_are_retained(self) -> None:
        repository = InMemoryCancellationSnapshotRepository()
        original = snapshot()
        for candidate in (None, replace(original, payment_version=True),
                          replace(original, facts=replace(original.facts, captured_minor=1.5)),
                          replace(original, facts=replace(original.facts, eta_as_of=original.facts.eta_as_of.replace(tzinfo=None)))):
            with self.assertRaises(ValueError):
                repository.put_snapshot(candidate)
        for changes in ({"eta_at": None}, {"eta_as_of": original.facts.eta_as_of - timedelta(days=1)}):
            current = replace(original, facts=replace(original.facts, **changes))
            repository.put_snapshot(current)
            self.assertEqual(repository.get_snapshot(SESSION_ID, CUSTOMER_ID, ORDER_ID), current)

    def test_invalid_lookup_scope_is_rejected(self) -> None:
        repository = InMemoryCancellationSnapshotRepository()
        for key in (("", CUSTOMER_ID, ORDER_ID), (SESSION_ID, None, ORDER_ID), (SESSION_ID, CUSTOMER_ID, 123)):
            with self.assertRaises(ValueError):
                repository.get_snapshot(*key)
