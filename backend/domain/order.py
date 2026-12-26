"""Minimal synthetic order data for session-scoped lookups."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Order:
    """An order belonging to one demo session and customer."""

    session_id: str
    customer_id: str
    order_id: str
    product: str
    delivery_estimate: datetime | None = None