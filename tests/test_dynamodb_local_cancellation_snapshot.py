"""Opt-in cancellation reads against disposable synthetic DynamoDB Local tables."""

import os
from datetime import timedelta
from hashlib import sha256
import unittest
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.cancellation_proposal_repository import CancellationProposalState, InMemoryCancellationProposalRepository
from backend.cancellation_proposal_service import CancellationProposalService
from backend.cancellation_snapshot_repository import CancellationSnapshotUnavailableError
from backend.domain.cancellation_eligibility import CancellationReason
from backend.domain.cancellation_proposal import CancellationRevalidationReason
from backend.dynamodb_cancellation_snapshot_repository import DynamoDBCancellationSnapshotRepository
from backend.dynamodb_order_repository import DynamoDBOrderRepository
from backend.dynamodb_session_repository import DynamoDBSessionRepository
from backend.session_service import SessionValidationService
from tests.cancellation_snapshot_fixtures import (
    CUSTOMER_ID, NOW, ORDER_ID, PK, SESSION_ID, order_item, payment_item, snapshot, wire_item,
)


class FixedClock:
    def now(self):
        return NOW


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalCancellationSnapshot(unittest.TestCase):
    """Use only a temporary table at the fixed loopback endpoint, never Shop or AWS."""

    def setUp(self) -> None:
        self.table_name = f"TestCancellationSnapshot{uuid4().hex}"
        connection = dict(
            endpoint_url="http://127.0.0.1:8000", region_name="us-east-1",
            aws_access_key_id="local", aws_secret_access_key="local",
            config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
        )
        self.client = boto3.client("dynamodb", **connection)
        try:
            self.client.create_table(
                TableName=self.table_name,
                KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                           {"AttributeName": "SK", "KeyType": "RANGE"}],
                AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                      {"AttributeName": "SK", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
        except (BotoCoreError, ClientError, OSError):
            raise AssertionError("Start DynamoDB Local at http://127.0.0.1:8000 before these tests") from None
        self.addCleanup(self._delete_test_table)
        self.client.get_waiter("table_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )
        self.table = boto3.resource("dynamodb", **connection).Table(self.table_name)
        self.reference = "synthetic-cancellation-session-reference"
        self._seed([
            self._session_item(self.reference, SESSION_ID), order_item(), payment_item(),
        ])
        self.clock = FixedClock()
        self.source = DynamoDBCancellationSnapshotRepository(self.client, self.table_name, "cancel-v1")
        self.service = CancellationProposalService(
            SessionValidationService(DynamoDBSessionRepository(self.table), self.clock),
            InMemoryCancellationProposalRepository(self.clock), self.clock, self.source,
        )

    def _delete_test_table(self) -> None:
        self.client.delete_table(TableName=self.table_name)
        self.client.get_waiter("table_not_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )

    @staticmethod
    def _session_item(reference: str, session_id: str) -> dict:
        return {
            "PK": f"SESSION#{sha256(reference.encode('utf-8')).hexdigest()}", "SK": "META",
            "session_id": session_id, "customer_id": CUSTOMER_ID,
            "expires_at": (NOW + timedelta(minutes=30)).isoformat(),
        }

    def _seed(self, items: list[dict]) -> None:
        self.client.transact_write_items(TransactItems=[
            {"Put": {"TableName": self.table_name, "Item": wire_item(item)}} for item in items
        ])

    def _get(self, sk: str) -> dict | None:
        return self.table.get_item(Key={"PK": PK, "SK": sk}, ConsistentRead=True).get("Item")

    def _prepare(self):
        return self.service.prepare(self.reference, ORDER_ID, "synthetic-conversation", NOW, 48).proposal

    def test_live_order_change_invalidates_proposal_without_cancellation_or_payment_writes(self) -> None:
        self.assertEqual(self.source.get_snapshot(SESSION_ID, CUSTOMER_ID, ORDER_ID), snapshot())
        proposal = self._prepare()
        self.assertEqual(proposal.snapshot, snapshot())
        self.assertEqual(self.service.revalidate(self.reference, proposal.conversation_id, proposal.proposal_ref).reason,
                         CancellationRevalidationReason.VALID)
        changed_order = dict(order_item(), status="SHIPPED", version=8)
        self.table.put_item(Item=changed_order)

        result = self.service.revalidate(self.reference, proposal.conversation_id, proposal.proposal_ref)

        self.assertEqual(result.reason, CancellationRevalidationReason.NOT_ELIGIBLE)
        self.assertEqual(result.eligibility.reason, CancellationReason.ORDER_NOT_CANCELLABLE)
        stored = self.service.get(self.reference, proposal.conversation_id, proposal.proposal_ref)
        self.assertEqual((stored.state, stored.version), (CancellationProposalState.INVALIDATED, 2))
        self.assertEqual(self._get(f"ORDER#{ORDER_ID}"), changed_order)
        self.assertEqual(self._get(f"PAYMENT_BY_ORDER#{ORDER_ID}"), payment_item())

    def test_same_order_identifier_in_another_session_is_isolated(self) -> None:
        other_reference = "synthetic-other-session-reference"
        self._seed([self._session_item(other_reference, "session-b")])
        self.assertIsNone(self.service.prepare(other_reference, ORDER_ID, "synthetic-conversation", NOW, 48))
        self.assertIsNone(self.service.prepare(other_reference, "missing-order", "synthetic-conversation", NOW, 48))
        other_pk = f"SESSION#session-b#CUSTOMER#{CUSTOMER_ID}"
        other_order = dict(order_item(), PK=other_pk, session_id="session-b", product="Synthetic control order")
        other_payment = dict(payment_item(), PK=other_pk, session_id="session-b", payment_id="synthetic-control-payment")
        self._seed([other_order, other_payment])

        proposal = self.service.prepare(other_reference, ORDER_ID, "synthetic-conversation", NOW, 48).proposal

        self.assertEqual(proposal.snapshot.product, "Synthetic control order")
        self.assertEqual(proposal.snapshot.payment_id, "synthetic-control-payment")
        self.assertEqual(self.source.get_snapshot(SESSION_ID, CUSTOMER_ID, ORDER_ID), snapshot())

    def test_legacy_m2_order_stays_readable_but_cannot_supply_cancellation_facts(self) -> None:
        legacy = {name: value for name, value in order_item().items()
                  if name in {"PK", "SK", "session_id", "customer_id", "order_id", "product", "delivery_estimate"}}
        self.table.put_item(Item=legacy)
        order = DynamoDBOrderRepository(self.table).get_order(SESSION_ID, CUSTOMER_ID, ORDER_ID)
        self.assertEqual(order.product, legacy["product"])
        with self.assertRaises(CancellationSnapshotUnavailableError):
            self._prepare()
        self.assertEqual(self._get(f"ORDER#{ORDER_ID}"), legacy)

    def test_missing_or_mismatched_payment_is_unavailable_without_defaults(self) -> None:
        for payment in (None, dict(payment_item(), order_id="different-order")):
            with self.subTest(payment_exists=payment is not None):
                if payment is None:
                    self.table.delete_item(Key={"PK": PK, "SK": f"PAYMENT_BY_ORDER#{ORDER_ID}"})
                else:
                    self.table.put_item(Item=payment)
                with self.assertRaises(CancellationSnapshotUnavailableError):
                    self._prepare()
                self.assertEqual(self._get(f"ORDER#{ORDER_ID}"), order_item())

    def test_deleted_order_invalidates_proposal_and_ignores_orphan_payment(self) -> None:
        proposal = self._prepare()
        self.table.delete_item(Key={"PK": PK, "SK": f"ORDER#{ORDER_ID}"})

        result = self.service.revalidate(self.reference, proposal.conversation_id, proposal.proposal_ref)

        self.assertEqual(result.reason, CancellationRevalidationReason.NOT_FOUND)
        self.assertEqual(result.proposal_version, 2)
        self.assertEqual(self.service.get(self.reference, proposal.conversation_id, proposal.proposal_ref).state,
                         CancellationProposalState.INVALIDATED)
        self.assertIsNone(self._get(f"ORDER#{ORDER_ID}"))
        self.assertEqual(self._get(f"PAYMENT_BY_ORDER#{ORDER_ID}"), payment_item())
