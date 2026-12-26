"""Scoped order lookup through an injected DynamoDB table."""

from datetime import datetime
from typing import Any

from boto3.dynamodb.conditions import Key

from backend.domain.order import Order


class DynamoDBOrderRepository:
    """Read orders using a scope already validated by the calling service.

    This repository does not authorize access or create an AWS client.
    """

    def __init__(self, table: Any) -> None:
        self._table = table

    def get_order(self, session_id: str, customer_id: str, order_id: str) -> Order | None:
        """Read one scoped order; only a truly absent item returns None."""
        pk = f"SESSION#{session_id}#CUSTOMER#{customer_id}"
        sk = f"ORDER#{order_id}"
        response = self._table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True)
        if "Item" not in response:
            return None
        return self._parse_order(response["Item"], session_id, customer_id, order_id)

    def list_orders(self, session_id: str, customer_id: str) -> list[Order]:
        """Query every page in the validated scope and sort by order_id."""
        pk = f"SESSION#{session_id}#CUSTOMER#{customer_id}"
        orders: list[Order] = []
        start_key = None
        while True:
            arguments = {
                "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("ORDER#"),
                "ConsistentRead": True,
            }
            if start_key is not None:
                arguments["ExclusiveStartKey"] = start_key
            page = self._table.query(**arguments)
            for item in page["Items"]:
                if not isinstance(item, dict) or not isinstance(item.get("SK"), str) or not item["SK"].startswith("ORDER#"):
                    raise ValueError("Malformed order: invalid sort key")
                orders.append(self._parse_order(item, session_id, customer_id, item["SK"][len("ORDER#"):]))
            start_key = page.get("LastEvaluatedKey")
            if not start_key:
                break
        return sorted(orders, key=lambda order: order.order_id)

    @staticmethod
    def _parse_order(item: Any, session_id: str, customer_id: str, order_id: str) -> Order:
        """Validate stored identifiers and convert a scoped item to an Order."""
        pk = f"SESSION#{session_id}#CUSTOMER#{customer_id}"
        sk = f"ORDER#{order_id}"
        if not isinstance(item, dict) or any(
            item.get(name) != value
            for name, value in (
                ("PK", pk), ("SK", sk), ("session_id", session_id),
                ("customer_id", customer_id), ("order_id", order_id),
            )
        ):
            raise ValueError("Malformed order: missing or inconsistent scope and identifiers")

        product = item.get("product")
        if not isinstance(product, str) or not product:
            raise ValueError("Malformed order: product must be a non-empty string")

        estimate = item.get("delivery_estimate")
        if estimate is not None:
            if not isinstance(estimate, str):
                raise ValueError("Malformed order: delivery_estimate must be an ISO datetime string")
            try:
                estimate = datetime.fromisoformat(estimate)
            except ValueError as error:
                raise ValueError("Malformed order: invalid delivery_estimate") from error
            if estimate.tzinfo is None or estimate.utcoffset() is None:
                raise ValueError("Malformed order: delivery_estimate must be timezone-aware")

        return Order(session_id, customer_id, order_id, product, estimate)