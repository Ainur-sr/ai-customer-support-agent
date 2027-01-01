"""Validate and represent order-list items without exposing internal scope."""

import re
from datetime import datetime, timezone
from typing import Any

from backend.domain.order import Order


_ORDER_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z", re.ASCII)


def public_order_fields(order: Order) -> dict[str, Any]:
    """Validate an order and prepare its three public fields."""
    if (not isinstance(order, Order) or not isinstance(order.order_id, str)
            or _ORDER_ID.fullmatch(order.order_id) is None
            or not isinstance(order.product, str) or not order.product):
        raise ValueError("Invalid stored order")
    estimate = order.delivery_estimate
    if estimate is not None:
        if not isinstance(estimate, datetime) or estimate.tzinfo is None or estimate.utcoffset() is None:
            raise ValueError("Invalid stored delivery estimate")
        estimate = estimate.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return {"orderId": order.order_id, "product": order.product, "deliveryEstimate": estimate}