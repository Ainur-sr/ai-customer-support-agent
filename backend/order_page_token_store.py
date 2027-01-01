"""Process-local, non-durable continuation tokens for internal order listings."""

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from threading import Lock

from backend.domain.clock import Clock
from backend.order_repository import validate_page_request


_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
_MAX_COLLISION_ATTEMPTS = 5
_ORDERS_LIST = "orders-list"


class InvalidOrderPageTokenError(ValueError):
    """The token is unavailable for this scope and page size."""


@dataclass(frozen=True, repr=False)
class _Entry:
    purpose: str = field(repr=False)
    session_id: str = field(repr=False)
    customer_id: str = field(repr=False)
    after_order_id: str = field(repr=False)
    limit: int = field(repr=False)
    expires_at: datetime = field(repr=False)


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _scope(session_id: str, customer_id: str) -> None:
    if not isinstance(session_id, str) or not session_id or not isinstance(customer_id, str) or not customer_id:
        raise ValueError("Trusted session and customer IDs are required")


class InMemoryOrderPageTokenStore:
    """Store opaque tokens only for the orders-list use case within one process.

    Callers must validate the session reference before *each* issuance or
    resolution, then supply the trusted session/customer IDs and page limit.
    This store does not authenticate sessions or accept session references.
    Tokens disappear on restart and are not shared between processes.
    """

    def __init__(self, clock: Clock, lifetime: timedelta, max_entries: int) -> None:
        if not isinstance(lifetime, timedelta) or lifetime <= timedelta(0):
            raise ValueError("Token lifetime must be a positive timedelta")
        if type(max_entries) is not int or max_entries <= 0:
            raise ValueError("Token capacity must be a positive integer")
        self._clock = clock
        self._lifetime = lifetime
        self._max_entries = max_entries
        self._entries: dict[str, _Entry] = {}
        self._lock = Lock()

    def _remove_expired(self, now: datetime) -> None:
        for token, entry in list(self._entries.items()):
            if now >= entry.expires_at:
                del self._entries[token]

    def issue(
        self, session_id: str, customer_id: str, after_order_id: str,
        limit: int, session_expires_at: datetime,
    ) -> str:
        """Issue a random continuation token for an already validated session."""
        _scope(session_id, customer_id)
        validate_page_request(limit, after_order_id)
        if after_order_id is None:
            raise ValueError("A continuation cursor is required")
        expiration = _utc(session_expires_at, "Session expiration")
        with self._lock:
            now = _utc(self._clock.now(), "Clock time")
            if now >= expiration:
                raise ValueError("Session expiration must be in the future")
            self._remove_expired(now)
            if len(self._entries) >= self._max_entries:
                raise RuntimeError("Order page token store is full")
            expires_at = min(now + self._lifetime, expiration)
            for _ in range(_MAX_COLLISION_ATTEMPTS):
                token = secrets.token_urlsafe(32)
                if token not in self._entries:
                    self._entries[token] = _Entry(
                        _ORDERS_LIST, session_id, customer_id, after_order_id, limit, expires_at,
                    )
                    return token
            raise RuntimeError("Unable to allocate order page token")

    def resolve(self, token: str, session_id: str, customer_id: str, limit: int) -> str:
        """Return the internal cursor only for a live matching orders-list token.

        The caller must revalidate the session before calling this method.
        """
        _scope(session_id, customer_id)
        validate_page_request(limit, None)
        if not isinstance(token, str) or _TOKEN_PATTERN.fullmatch(token) is None:
            raise InvalidOrderPageTokenError("Order page token unavailable")
        with self._lock:
            now = _utc(self._clock.now(), "Clock time")
            entry = self._entries.get(token)
            if entry is None or now >= entry.expires_at:
                if entry is not None:
                    del self._entries[token]
                raise InvalidOrderPageTokenError("Order page token unavailable")
            if (entry.purpose, entry.session_id, entry.customer_id, entry.limit) != (
                _ORDERS_LIST, session_id, customer_id, limit,
            ):
                raise InvalidOrderPageTokenError("Order page token unavailable")
            return entry.after_order_id