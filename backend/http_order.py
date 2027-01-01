"""Standalone local HTTP API v2 adapter for one session-scoped order.

No dispatcher registration, server, Lambda entry point, or AWS client is provided.
"""

import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping

from backend.domain.order import Order
from backend.order_service import OrderService
from backend.session_service import InvalidSessionError


_ORDER_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z", re.ASCII)
_REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z", re.ASCII)
_ORDER_PATH = "/api/orders/"
_COMMON_HEADERS = {"Content-Type": "application/json", "Cache-Control": "no-store"}


def _response(status: int, code: str, message: str, *, challenge: bool = False) -> dict[str, Any]:
    headers = dict(_COMMON_HEADERS)
    if challenge:
        headers["WWW-Authenticate"] = 'DemoSession realm="demo"'
    return {
        "statusCode": status,
        "headers": headers,
        "body": json.dumps({"error": {"code": code, "message": message}}, separators=(",", ":")),
    }


def handle_order_request(event: Mapping[str, Any], orders: OrderService) -> dict[str, Any]:
    """Handle only GET /api/orders/{orderId}; never log or echo request data."""
    context = event.get("requestContext") if isinstance(event, Mapping) else None
    http = context.get("http") if isinstance(context, Mapping) else None
    path = event.get("rawPath") if isinstance(event, Mapping) else None
    if not isinstance(http, Mapping) or http.get("method") != "GET" or not isinstance(path, str) or not path.startswith(_ORDER_PATH):
        return _response(404, "NOT_FOUND", "Not found.")

    order_id = path[len(_ORDER_PATH):]
    if _ORDER_ID.fullmatch(order_id) is None:
        return _response(400, "INVALID_REQUEST", "Invalid request.")

    headers = event.get("headers")
    values = [value for key, value in headers.items()
              if isinstance(key, str) and key.lower() == "x-demo-session"] if isinstance(headers, Mapping) else []
    if len(values) != 1 or not isinstance(values[0], str) or _REFERENCE.fullmatch(values[0]) is None:
        return _response(401, "SESSION_UNAVAILABLE", "Session unavailable.", challenge=True)

    try:
        query = event.get("queryStringParameters")
        raw_query = event.get("rawQueryString", "")
        body = event.get("body")
        if (query not in (None, {}) or raw_query != ""
                or (body is not None and (not isinstance(body, str) or body != ""))):
            orders.validate_session(values[0])
            return _response(400, "INVALID_REQUEST", "Invalid request.")

        order = orders.get_order(values[0], order_id)
        if order is None:
            return _response(404, "ORDER_NOT_FOUND", "Order not found.")
        if (not isinstance(order, Order) or order.order_id != order_id
                or not isinstance(order.product, str) or not order.product):
            raise ValueError("Invalid stored order")
        estimate = order.delivery_estimate
        if estimate is not None:
            if not isinstance(estimate, datetime) or estimate.tzinfo is None or estimate.utcoffset() is None:
                raise ValueError("Invalid stored delivery estimate")
            estimate = estimate.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        payload = {"orderId": order.order_id, "product": order.product, "deliveryEstimate": estimate}
        return {"statusCode": 200, "headers": dict(_COMMON_HEADERS),
                "body": json.dumps(payload, separators=(",", ":"))}
    except InvalidSessionError:
        return _response(401, "SESSION_UNAVAILABLE", "Session unavailable.", challenge=True)
    except Exception:
        return _response(503, "SERVICE_UNAVAILABLE", "Service temporarily unavailable.")
