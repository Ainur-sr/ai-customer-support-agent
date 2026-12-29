"""Local, dependency-injected HTTP API v2 adapter for reading a demo session.

No server or Lambda entry point is provided. Do not expose this adapter publicly:
rate-limit admission and deployment safeguards have not been implemented.
"""

import json
import re
from datetime import timezone
from typing import Any, Mapping

from backend.session_service import InvalidSessionError, SessionValidationService


_REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z", re.ASCII)
_COMMON_HEADERS = {"Content-Type": "application/json", "Cache-Control": "no-store"}
_CHALLENGE = 'DemoSession realm="demo"'


def _response(status: int, payload: dict[str, Any], *, challenge: bool = False) -> dict[str, Any]:
    headers = dict(_COMMON_HEADERS)
    if challenge:
        headers["WWW-Authenticate"] = _CHALLENGE
    return {"statusCode": status, "headers": headers, "body": json.dumps(payload, separators=(",", ":"))}


def handle_session_request(event: Mapping[str, Any], sessions: SessionValidationService) -> dict[str, Any]:
    """Handle only GET /api/session; never log or echo request data."""
    http = event.get("requestContext", {}).get("http", {}) if isinstance(event, Mapping) else {}
    if not isinstance(http, Mapping) or http.get("method") != "GET" or event.get("rawPath") != "/api/session":
        return _response(404, {"error": {"code": "NOT_FOUND", "message": "Not found."}})

    headers = event.get("headers")
    values = [value for key, value in headers.items() if isinstance(key, str) and key.lower() == "x-demo-session"] if isinstance(headers, Mapping) else []
    if len(values) != 1 or not isinstance(values[0], str) or _REFERENCE.fullmatch(values[0]) is None:
        return _response(401, {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}}, challenge=True)

    try:
        session = sessions.validate(values[0])
        query = event.get("queryStringParameters")
        raw_query = event.get("rawQueryString", "")
        body = event.get("body")
        if (query not in (None, {}) or raw_query != ""
                or (body is not None and (not isinstance(body, str) or body != ""))):
            return _response(400, {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}})
        expires_at = session.expires_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except InvalidSessionError:
        return _response(401, {"error": {"code": "SESSION_UNAVAILABLE", "message": "Session unavailable."}}, challenge=True)
    except Exception:
        return _response(503, {"error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."}})

    return _response(200, {"current": True, "expiresAt": expires_at})
