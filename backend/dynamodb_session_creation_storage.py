"""Atomically write a demo session and its synthetic orders to Shop."""

from datetime import datetime
from hashlib import sha256
from typing import Any

from backend.domain.order import Order
from backend.domain.session import Session


class DynamoDBSessionCreationStorage:
    """Use an injected low-level DynamoDB client; never persist raw references."""

    def __init__(self, client: Any, table_name: str) -> None:
        if not table_name:
            raise ValueError("A table name is required")
        self._client = client
        self._table_name = table_name

    def save_session(self, reference: str, session: Session, orders: tuple[Order, Order]) -> None:
        """Conditionally create all three items in one transaction or raise."""
        if not isinstance(reference, str) or not reference:
            raise ValueError("A session reference is required")
        if not session.session_id or not session.customer_id:
            raise ValueError("Session identifiers are required")
        if (not isinstance(session.expires_at, datetime) or session.expires_at.tzinfo is None
                or session.expires_at.utcoffset() is None):
            raise ValueError("Session expiration must be timezone-aware")
        if len(orders) != 2 or any(
            (order.session_id, order.customer_id) != (session.session_id, session.customer_id)
            or not order.order_id for order in orders
        ) or orders[0].order_id == orders[1].order_id:
            raise ValueError("Two distinct orders in the session scope are required")

        digest = sha256(reference.encode("utf-8")).hexdigest()
        scope = f"SESSION#{session.session_id}#CUSTOMER#{session.customer_id}"
        session_item = {
            "PK": f"SESSION#{digest}",
            "SK": "META",
            "session_id": session.session_id,
            "customer_id": session.customer_id,
            "expires_at": session.expires_at.isoformat(),
        }
        items = [session_item]
        for order in orders:
            if not isinstance(order.product, str) or not order.product:
                raise ValueError("Order product must be a non-empty string")
            item = {
                "PK": scope,
                "SK": f"ORDER#{order.order_id}",
                "session_id": session.session_id,
                "customer_id": session.customer_id,
                "order_id": order.order_id,
                "product": order.product,
            }
            if order.delivery_estimate is not None:
                if (not isinstance(order.delivery_estimate, datetime)
                        or order.delivery_estimate.tzinfo is None
                        or order.delivery_estimate.utcoffset() is None):
                    raise ValueError("Delivery estimate must be timezone-aware")
                item["delivery_estimate"] = order.delivery_estimate.isoformat()
            items.append(item)

        self._client.transact_write_items(TransactItems=[
            {"Put": {
                "TableName": self._table_name,
                "Item": {name: {"S": value} for name, value in item.items()},
                "ConditionExpression": "attribute_not_exists(PK) AND attribute_not_exists(SK)",
            }}
            for item in items
        ])