"""Read one versioned order/payment snapshot through an injected DynamoDB client."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import BotoCoreError, ClientError

from backend.cancellation_snapshot_repository import CancellationSnapshotUnavailableError
from backend.domain.cancellation_eligibility import CancellationFacts
from backend.domain.cancellation_proposal import CancellationSnapshot, validate_cancellation_snapshot


class DynamoDBCancellationSnapshotRepository:
    """Use exact scoped keys in one TransactGetItems call, with no client creation.

    The caller must authenticate the session first. The policy version comes
    from trusted server configuration. Missing M3 fields are not defaulted.
    This adapter reads synthetic data and performs no writes or refunds.
    """

    def __init__(self, client: Any, table_name: str, policy_version: str) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (table_name, policy_version)):
            raise ValueError("A table name and server policy version are required")
        self._client = client
        self._table_name = table_name
        self._policy_version = policy_version
        self._decoder = TypeDeserializer()

    def _decode(self, slot: Any) -> dict | None:
        if slot is None or slot == {}:
            return None
        if (not isinstance(slot, dict) or set(slot) != {"Item"}
                or not isinstance(slot["Item"], dict) or not slot["Item"]):
            raise ValueError("Invalid transaction item")
        item = slot["Item"]
        if any(not isinstance(value, dict) or len(value) != 1 for value in item.values()):
            raise ValueError("Invalid attribute encoding")
        return {name: self._decoder.deserialize(value) for name, value in item.items()}

    @staticmethod
    def _integer(item: dict, name: str) -> int:
        value = item[name]
        if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
            raise ValueError("Invalid integer field")
        if isinstance(value, Decimal) and (not value.is_finite() or value != value.to_integral_value()):
            raise ValueError("Invalid integer field")
        if value < 0:
            raise ValueError("Invalid integer field")
        return int(value)

    @staticmethod
    def _time(value: Any) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Invalid timestamp field")
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("Timestamp requires a timezone")
        return instant.astimezone(timezone.utc)

    @staticmethod
    def _check_scope(item: dict, pk: str, sk: str, session_id: str, customer_id: str, order_id: str) -> None:
        expected = {"PK": pk, "SK": sk, "session_id": session_id,
                    "customer_id": customer_id, "order_id": order_id}
        if any(item.get(name) != value for name, value in expected.items()):
            raise ValueError("Invalid snapshot scope")

    def get_snapshot(self, session_id: str, customer_id: str, order_id: str) -> CancellationSnapshot | None:
        if any(not isinstance(value, str) or not value.strip() for value in (session_id, customer_id, order_id)):
            raise ValueError("A trusted snapshot scope and order identifier are required")
        pk = f"SESSION#{session_id}#CUSTOMER#{customer_id}"
        order_sk, payment_sk = f"ORDER#{order_id}", f"PAYMENT_BY_ORDER#{order_id}"
        try:
            response = self._client.transact_get_items(TransactItems=[
                {"Get": {"TableName": self._table_name, "Key": {"PK": {"S": pk}, "SK": {"S": sk}}}}
                for sk in (order_sk, payment_sk)
            ])
        except (BotoCoreError, ClientError, OSError):
            raise CancellationSnapshotUnavailableError("Cancellation snapshot is unavailable") from None
        try:
            slots = response["Responses"]
            if not isinstance(slots, list) or len(slots) != 2:
                raise ValueError("Invalid transaction response")
            order = self._decode(slots[0])
            if order is None:
                return None
            self._check_scope(order, pk, order_sk, session_id, customer_id, order_id)
            payment = self._decode(slots[1])
            if payment is None:
                raise ValueError("Payment data is unavailable")
            self._check_scope(payment, pk, payment_sk, session_id, customer_id, order_id)
            facts = CancellationFacts(
                order_status=order["status"], order_total_minor=self._integer(order, "total_minor"),
                order_currency=order["currency"], payment_status=payment["status"],
                payment_count=self._integer(payment, "payment_count"),
                captured_minor=self._integer(payment, "captured_minor"), payment_currency=payment["currency"],
                refund_count=self._integer(payment, "refund_count"), refunded_minor=self._integer(payment, "refunded_minor"),
                eta_at=self._time(order.get("delivery_estimate")), eta_as_of=self._time(order.get("delivery_as_of")),
                eta_quality=order["delivery_quality"],
            )
            snapshot = CancellationSnapshot(
                session_id=session_id, customer_id=customer_id, order_id=order_id, product=order["product"],
                payment_id=payment["payment_id"], original_method_ref=payment["original_method_ref"], facts=facts,
                order_version=self._integer(order, "version"), delivery_version=self._integer(order, "delivery_version"),
                payment_version=self._integer(payment, "version"), policy_version=self._policy_version,
            )
            validate_cancellation_snapshot(snapshot)
            return snapshot
        except (KeyError, TypeError, ValueError, ArithmeticError):
            raise CancellationSnapshotUnavailableError("Cancellation snapshot is unavailable") from None
