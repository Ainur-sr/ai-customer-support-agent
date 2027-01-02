"""Offline wire-format, ownership, and failure checks for snapshot reads."""

import unittest
from copy import deepcopy
from datetime import timezone
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from backend.cancellation_snapshot_repository import CancellationSnapshotUnavailableError
from backend.dynamodb_cancellation_snapshot_repository import DynamoDBCancellationSnapshotRepository
from tests.cancellation_snapshot_fixtures import (
    CUSTOMER_ID, ORDER_ID, PK, SESSION_ID, order_item, payment_item, snapshot, wire_item,
)


class TestDynamoDBCancellationSnapshotRepository(unittest.TestCase):
    def setUp(self) -> None:
        self.client = Mock()
        self.repository = DynamoDBCancellationSnapshotRepository(self.client, "SyntheticShop", "cancel-v1")
        self.response(order_item(), payment_item())

    def response(self, order: dict, payment: dict) -> None:
        self.client.transact_get_items.return_value = {"Responses": [{"Item": wire_item(order)},
                                                                    {"Item": wire_item(payment)}]}

    def read(self):
        return self.repository.get_snapshot(SESSION_ID, CUSTOMER_ID, ORDER_ID)

    def test_one_transaction_reads_only_the_two_authorized_keys(self) -> None:
        self.assertEqual(self.read(), snapshot())
        self.client.transact_get_items.assert_called_once_with(TransactItems=[
            {"Get": {"TableName": "SyntheticShop", "Key": {"PK": {"S": PK}, "SK": {"S": sk}}}}
            for sk in (f"ORDER#{ORDER_ID}", f"PAYMENT_BY_ORDER#{ORDER_ID}")
        ])
        self.client.get_item.assert_not_called()
        self.client.query.assert_not_called()
        self.client.scan.assert_not_called()

    def test_absent_order_returns_none_without_exposing_orphan_payment_data(self) -> None:
        for empty in (None, {}):
            self.client.transact_get_items.return_value = {"Responses": [empty, "synthetic-unrelated-data"]}
            self.assertIsNone(self.read())

    def test_existing_order_without_payment_data_is_unavailable(self) -> None:
        for empty in (None, {}):
            self.client.transact_get_items.return_value = {"Responses": [{"Item": wire_item(order_item())}, empty]}
            with self.assertRaises(CancellationSnapshotUnavailableError):
                self.read()

    def test_legacy_order_is_not_given_cancellable_status_amount_or_versions(self) -> None:
        legacy = {name: value for name, value in order_item().items()
                  if name in ("PK", "SK", "session_id", "customer_id", "order_id", "product", "delivery_estimate")}
        self.response(legacy, payment_item())
        with self.assertRaises(CancellationSnapshotUnavailableError):
            self.read()

    def test_every_required_field_and_scope_association_is_checked(self) -> None:
        required = (
            ("order", ("status", "version", "total_minor", "currency", "delivery_version", "delivery_quality", "product")),
            ("payment", ("payment_id", "original_method_ref", "status", "version", "payment_count",
                         "captured_minor", "currency", "refund_count", "refunded_minor")),
        )
        for kind, names in required:
            for name in names:
                with self.subTest(kind=kind, field=name):
                    order, payment = order_item(), payment_item()
                    del (order if kind == "order" else payment)[name]
                    self.response(order, payment)
                    with self.assertRaises(CancellationSnapshotUnavailableError):
                        self.read()
        for kind in ("order", "payment"):
            for field in ("PK", "SK", "session_id", "customer_id", "order_id"):
                with self.subTest(kind=kind, field=field):
                    order, payment = order_item(), payment_item()
                    (order if kind == "order" else payment)[field] = "synthetic-other-scope"
                    self.response(order, payment)
                    with self.assertRaises(CancellationSnapshotUnavailableError):
                        self.read()

    def test_numbers_are_integral_nonnegative_and_never_booleans(self) -> None:
        baseline = {"Responses": [{"Item": wire_item(order_item())}, {"Item": wire_item(payment_item())}]}
        for slot, field in ((0, "version"), (0, "total_minor"), (1, "payment_count"), (1, "refunded_minor")):
            for encoded in ({"BOOL": True}, {"N": "1.5"}, {"N": "-1"}, {"S": "1"},
                            {"NULL": True}, {"N": "NaN"}, {"N": "Infinity"}):
                with self.subTest(slot=slot, field=field, encoded=encoded):
                    response = deepcopy(baseline)
                    response["Responses"][slot]["Item"][field] = encoded
                    self.client.transact_get_items.return_value = response
                    with self.assertRaises(CancellationSnapshotUnavailableError):
                        self.read()

    def test_unknown_eta_and_observation_are_preserved_without_guessing(self) -> None:
        order = order_item()
        del order["delivery_estimate"]
        order["delivery_as_of"] = None
        self.response(order, payment_item())
        result = self.read()
        self.assertIsNone(result.facts.eta_at)
        self.assertIsNone(result.facts.eta_as_of)

    def test_timestamps_are_aware_and_normalized_to_utc(self) -> None:
        order = order_item()
        order.update(delivery_estimate="2027-01-04T06:00:00-06:00", delivery_as_of="2027-01-01T06:00:00-06:00")
        self.response(order, payment_item())
        result = self.read()
        self.assertEqual(result, snapshot())
        self.assertIs(result.facts.eta_at.tzinfo, timezone.utc)
        for field in ("delivery_estimate", "delivery_as_of"):
            for value in ("2027-01-01T12:00:00", "synthetic-invalid-time", 123):
                order = order_item()
                order[field] = value
                self.response(order, payment_item())
                with self.assertRaises(CancellationSnapshotUnavailableError):
                    self.read()

    def test_business_ineligibility_remains_current_data(self) -> None:
        order = order_item()
        order["status"] = "SHIPPED"
        self.response(order, payment_item())
        self.assertEqual(self.read().facts.order_status, "SHIPPED")

    def test_malformed_transaction_responses_never_look_like_absence(self) -> None:
        for response in ({}, {"Responses": None}, {"Responses": []}, {"Responses": [{}]},
                         {"Responses": ["invalid", {}]}, {"Responses": [{"Item": {}}, {}]},
                         {"Responses": [{"Item": {"PK": {"S": PK, "N": "1"}}}, {}]}):
            with self.subTest(response=response):
                self.client.transact_get_items.return_value = response
                with self.assertRaises(CancellationSnapshotUnavailableError):
                    self.read()

    def test_transport_failure_is_generic_and_never_not_found(self) -> None:
        self.client.transact_get_items.side_effect = ClientError(
            {"Error": {"Code": "TransactionCanceledException", "Message": "synthetic-private-details"}},
            "TransactGetItems",
        )
        with (patch("logging.Logger._log") as log, patch("builtins.print") as output):
            with self.assertRaises(CancellationSnapshotUnavailableError) as failure:
                self.read()
        self.assertEqual(str(failure.exception), "Cancellation snapshot is unavailable")
        log.assert_not_called()
        output.assert_not_called()

    def test_configuration_and_key_inputs_are_explicit(self) -> None:
        for table, policy in (("", "cancel-v1"), ("SyntheticShop", ""), (None, "cancel-v1")):
            with self.assertRaises(ValueError):
                DynamoDBCancellationSnapshotRepository(self.client, table, policy)
        for key in (("", CUSTOMER_ID, ORDER_ID), (SESSION_ID, None, ORDER_ID), (SESSION_ID, CUSTOMER_ID, 123)):
            with self.assertRaises(ValueError):
                self.repository.get_snapshot(*key)
        self.client.transact_get_items.assert_not_called()
