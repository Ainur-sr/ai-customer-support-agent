"""Local, dependency-injected HTTP API v2 adapter for demo session creation.

No server or Lambda entry point is provided. Public creation requires admission
controls and deployment safeguards that are not implemented here.
"""

import base64
import binascii
import json
from datetime import timezone
from typing import Any, Mapping

from backend.session_creation import SessionCreationService


MAX_BODY_BYTES = 4096
MAX_BASE64_CHARS = 4 * ((MAX_BODY_BYTES + 2) // 3)
_HEADERS = {"Content-Type": "application/json", "Cache-Control": "no-store"}


def _response(status: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {"statusCode": status, "headers": dict(_HEADERS),
            "body": json.dumps(payload, separators=(",", ":"))}


def _valid_request(event: Mapping[str, Any]) -> bool:
    if event.get("queryStringParameters") not in (None, {}) or event.get("rawQueryString", "") != "":
        return False
    body = event.get("body")
    if not isinstance(body, str):
        return False
    encoded = event.get("isBase64Encoded", False)
    if not isinstance(encoded, bool):
        return False
    try:
        if encoded:
            if len(body) > MAX_BASE64_CHARS:
                return False
            raw = body.encode("ascii")
            data = base64.b64decode(raw, validate=True)
        else:
            if len(body) > MAX_BODY_BYTES:
                return False
            data = body.encode("utf-8")
        if len(data) > MAX_BODY_BYTES:
            return False
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError, binascii.Error):
        return False
    return isinstance(parsed, dict) and not parsed


def handle_session_creation_request(event: Mapping[str, Any], sessions: SessionCreationService) -> dict[str, Any]:
    """Handle only POST /api/sessions without logging request or service details."""
    http = event.get("requestContext", {}).get("http", {}) if isinstance(event, Mapping) else {}
    if not isinstance(http, Mapping) or http.get("method") != "POST" or event.get("rawPath") != "/api/sessions":
        return _response(404, {"error": {"code": "NOT_FOUND", "message": "Not found."}})

    if not _valid_request(event):
        return _response(400, {"error": {"code": "INVALID_REQUEST", "message": "Invalid request."}})

    try:
        result = sessions.create_session_details()
        expires_at = result.expires_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        # A storage exception can follow an uncertain write; never retry automatically.
        return _response(503, {"error": {"code": "SERVICE_UNAVAILABLE", "message": "Service temporarily unavailable."}})

    return _response(201, {"sessionReference": result.reference, "expiresAt": expires_at})
