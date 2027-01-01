"""Local HTTP API v2 adapter for GET /api/orders.

Composition enables this route only with an injected repository and token store.
This is not a public endpoint.
"""

import json
import re
from typing import Any, Mapping
from urllib.parse import unquote_to_bytes

from backend.order_page_token_store import InvalidOrderPageTokenError
from backend.order_page_representation import public_order_fields
from backend.order_service import OrderService, TokenizedOrderPage
from backend.session_service import InvalidSessionError


_REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z", re.ASCII)
_DECIMAL = re.compile(r"[0-9]+\Z", re.ASCII)
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_MAX_QUERY_LENGTH = 4096
_MAX_PARAMETERS = 2
_HEADERS = {"Content-Type": "application/json", "Cache-Control": "no-store"}


def _response(status: int, payload: dict[str, Any], *, challenge: bool = False) -> dict[str, Any]:
    headers = dict(_HEADERS)
    if challenge:
        headers["WWW-Authenticate"] = 'DemoSession realm="demo"'
    return {"statusCode": status, "headers": headers,
            "body": json.dumps(payload, separators=(",", ":"))}


def _error(status: int, code: str, message: str, *, challenge: bool = False) -> dict[str, Any]:
    return _response(status, {"error": {"code": code, "message": message}}, challenge=challenge)


def _decode(component: str) -> str:
    if _BAD_ESCAPE.search(component):
        raise ValueError("Malformed query escape")
    return unquote_to_bytes(component.replace("+", " ")).decode("utf-8", errors="strict")


def _page_arguments(event: Mapping[str, Any]) -> tuple[int, str | None]:
    raw = event.get("rawQueryString", "")
    if not isinstance(raw, str) or len(raw) > _MAX_QUERY_LENGTH or not raw.isascii():
        raise ValueError("Invalid raw query")
    parsed: dict[str, str] = {}
    if raw:
        parts = raw.split("&")
        if len(parts) > _MAX_PARAMETERS:
            raise ValueError("Too many query parameters")
        for part in parts:
            if "=" not in part:
                raise ValueError("Query parameter requires a value")
            name, value = part.split("=", 1)
            name, value = _decode(name), _decode(value)
            if name not in ("limit", "pageToken") or not value or name in parsed:
                raise ValueError("Invalid query parameter")
            parsed[name] = value
    query = event.get("queryStringParameters")
    if query is not None:
        if (not isinstance(query, Mapping) or len(query) != len(parsed)
                or any(not isinstance(key, str) or not isinstance(value, str)
                       for key, value in query.items()) or dict(query) != parsed):
            raise ValueError("Inconsistent query parameters")
    limit_value = parsed.get("limit", "20")
    if _DECIMAL.fullmatch(limit_value) is None or not 1 <= int(limit_value) <= 50:
        raise ValueError("Invalid page limit")
    token = parsed.get("pageToken")
    return int(limit_value), token


def _serialize_page(page: TokenizedOrderPage, limit: int) -> dict[str, Any]:
    if (not isinstance(page, TokenizedOrderPage) or not isinstance(page.orders, list)
            or len(page.orders) > limit or (page.next_page_token is not None and
            (not isinstance(page.next_page_token, str) or _TOKEN.fullmatch(page.next_page_token) is None))):
        raise ValueError("Invalid order page")
    public_orders = [public_order_fields(order) for order in page.orders]
    return {"orders": public_orders, "nextPageToken": page.next_page_token}


def handle_order_list_request(event: Mapping[str, Any], orders: OrderService) -> dict[str, Any]:
    """Handle only GET /api/orders without logging or echoing request data."""
    context = event.get("requestContext") if isinstance(event, Mapping) else None
    http = context.get("http") if isinstance(context, Mapping) else None
    if (not isinstance(http, Mapping) or http.get("method") != "GET"
            or event.get("rawPath") != "/api/orders"):
        return _error(404, "NOT_FOUND", "Not found.")

    headers = event.get("headers")
    values = [value for key, value in headers.items()
              if isinstance(key, str) and key.lower() == "x-demo-session"] if isinstance(headers, Mapping) else []
    if len(values) != 1 or not isinstance(values[0], str) or _REFERENCE.fullmatch(values[0]) is None:
        return _error(401, "SESSION_UNAVAILABLE", "Session unavailable.", challenge=True)

    try:
        try:
            limit, token = _page_arguments(event)
            body = event.get("body")
            if body is not None and (not isinstance(body, str) or body != ""):
                raise ValueError("Unexpected body")
        except (ValueError, UnicodeError):
            orders.validate_session(values[0])
            return _error(400, "INVALID_REQUEST", "Invalid request.")

        page = orders.read_order_page_with_token(values[0], limit, token)
        return _response(200, _serialize_page(page, limit))
    except InvalidSessionError:
        return _error(401, "SESSION_UNAVAILABLE", "Session unavailable.", challenge=True)
    except InvalidOrderPageTokenError:
        return _error(400, "INVALID_REQUEST", "Invalid request.")
    except Exception:
        return _error(503, "SERVICE_UNAVAILABLE", "Service temporarily unavailable.")
