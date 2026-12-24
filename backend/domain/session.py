"""Trusted demo session data returned only after validation."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Session:
    """A demo session with a server-defined expiration instant."""

    session_id: str
    customer_id: str
    expires_at: datetime