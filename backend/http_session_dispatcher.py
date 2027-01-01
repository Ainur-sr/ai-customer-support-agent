"""Local-only dispatcher for the injected session HTTP API v2 adapters.

This is not a server or Lambda entry point. Admission and rate limiting are
not implemented; do not expose session creation publicly.
"""

import json
from typing import Any, Mapping

from backend.http_order import handle_order_request
from backend.http_order_list import handle_order_list_request
from backend.http_session import handle_session_request
from backend.http_session_creation import handle_session_creation_request
from backend.order_service import OrderService
from backend.session_creation import SessionCreationService
from backend.session_service import SessionValidationService


def _error(status: int, code: str, message: str) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
        "body": json.dumps({"error": {"code": code, "message": message}}, separators=(",", ":")),
    }


def dispatch_session_request(
    event: Mapping[str, Any], creator: SessionCreationService, validator: SessionValidationService,
    orders: OrderService | None = None,
    *, enable_order_list: bool = False,
) -> dict[str, Any]:
    """Pass matching events unchanged to their adapters; never log request data."""
    if not isinstance(event, Mapping):
        return _error(400, "INVALID_REQUEST", "Invalid request.")
    context = event.get("requestContext")
    if not isinstance(context, Mapping):
        return _error(400, "INVALID_REQUEST", "Invalid request.")
    http = context.get("http")
    if not isinstance(http, Mapping):
        return _error(400, "INVALID_REQUEST", "Invalid request.")
    method = http.get("method")
    path = event.get("rawPath")
    if not isinstance(method, str) or not isinstance(path, str):
        return _error(400, "INVALID_REQUEST", "Invalid request.")

    if method == "POST" and path == "/api/sessions":
        return handle_session_creation_request(event, creator)
    if method == "GET" and path == "/api/session":
        return handle_session_request(event, validator)
    if method == "GET" and path == "/api/orders" and orders is not None and enable_order_list:
        return handle_order_list_request(event, orders)
    if method == "GET" and path.startswith("/api/orders/") and orders is not None:
        return handle_order_request(event, orders)
    return _error(404, "NOT_FOUND", "Not found.")
