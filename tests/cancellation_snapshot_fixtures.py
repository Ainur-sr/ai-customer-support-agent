"""Explicit synthetic M3 rows shared by offline and DynamoDB Local checks."""

from datetime import datetime, timezone

from boto3.dynamodb.types import TypeSerializer

from backend.domain.cancellation_eligibility import CancellationFacts
from backend.domain.cancellation_proposal import CancellationSnapshot


SESSION_ID = "session-a"
CUSTOMER_ID = "customer-a"
ORDER_ID = "synthetic-order"
PK = f"SESSION#{SESSION_ID}#CUSTOMER#{CUSTOMER_ID}"
NOW = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)


def order_item() -> dict:
    return {
        "PK": PK, "SK": f"ORDER#{ORDER_ID}", "session_id": SESSION_ID,
        "customer_id": CUSTOMER_ID, "order_id": ORDER_ID, "product": "Synthetic headphones",
        "status": "PROCESSING", "version": 7, "total_minor": 129900, "currency": "MXN",
        "delivery_estimate": "2027-01-04T12:00:00Z", "delivery_as_of": "2027-01-01T12:00:00Z",
        "delivery_quality": "EXACT", "delivery_version": 12,
    }


def payment_item() -> dict:
    return {
        "PK": PK, "SK": f"PAYMENT_BY_ORDER#{ORDER_ID}", "session_id": SESSION_ID,
        "customer_id": CUSTOMER_ID, "order_id": ORDER_ID, "payment_id": "synthetic-payment",
        "original_method_ref": "synthetic-method", "status": "CAPTURED", "version": 1,
        "payment_count": 1, "captured_minor": 129900, "currency": "MXN", "refund_count": 0,
        "refunded_minor": 0,
    }


def snapshot() -> CancellationSnapshot:
    facts = CancellationFacts("PROCESSING", 129900, "MXN", "CAPTURED", 1, 129900, "MXN", 0, 0,
                              datetime(2027, 1, 4, 12, tzinfo=timezone.utc), NOW, "EXACT")
    return CancellationSnapshot(SESSION_ID, CUSTOMER_ID, ORDER_ID, "Synthetic headphones", "synthetic-payment",
                                "synthetic-method", facts, 7, 12, 1, "cancel-v1")


def wire_item(item: dict) -> dict:
    serializer = TypeSerializer()
    return {name: serializer.serialize(value) for name, value in item.items()}
