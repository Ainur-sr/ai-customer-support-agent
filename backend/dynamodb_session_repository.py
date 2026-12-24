"""Look up demo sessions by a digest of the presented reference."""

from datetime import datetime
from hashlib import sha256
from typing import Any

from backend.domain.session import Session


class DynamoDBSessionRepository:
    """Read sessions from an injected DynamoDB table without validating expiry.

    The raw reference is never stored in the lookup item or logged here.
    SessionValidationService must check expiration before using the scope.
    """

    def __init__(self, table: Any) -> None:
        self._table = table

    def get_session(self, reference: str) -> Session | None:
        """Return a stored session or None only when the item is absent."""
        digest = sha256(reference.encode("utf-8")).hexdigest()
        pk = f"SESSION#{digest}"
        response = self._table.get_item(Key={"PK": pk, "SK": "META"}, ConsistentRead=True)
        if "Item" not in response:
            return None

        item = response["Item"]
        if not isinstance(item, dict) or item.get("PK") != pk or item.get("SK") != "META":
            raise ValueError("Malformed session record")

        session_id = item.get("session_id")
        customer_id = item.get("customer_id")
        if not isinstance(session_id, str) or not session_id or not isinstance(customer_id, str) or not customer_id:
            raise ValueError("Malformed session record")

        expiration = item.get("expires_at")
        if not isinstance(expiration, str):
            raise ValueError("Malformed session expiration")
        try:
            expires_at = datetime.fromisoformat(expiration)
        except ValueError:
            raise ValueError("Malformed session expiration") from None
        if expires_at.tzinfo is None or expires_at.utcoffset() is None:
            raise ValueError("Malformed session expiration: timezone required")

        return Session(session_id=session_id, customer_id=customer_id, expires_at=expires_at)