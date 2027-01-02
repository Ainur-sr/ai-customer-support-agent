"""Read trusted cancellation snapshots within an already validated scope."""

from threading import Lock
from typing import Iterable, Protocol

from backend.domain.cancellation_proposal import CancellationSnapshot, validate_cancellation_snapshot


class CancellationSnapshotUnavailableError(RuntimeError):
    """Current cancellation data could not be established reliably."""


class CancellationSnapshotRepository(Protocol):
    """Return current backend facts for one authorized order, or None if absent.

    Unreadable or inconsistent records must raise instead of returning None.
    """

    def get_snapshot(self, session_id: str, customer_id: str, order_id: str) -> CancellationSnapshot | None:
        ...


class InMemoryCancellationSnapshotRepository:
    """Keep explicit synthetic snapshots for local use, without authentication."""

    def __init__(self, snapshots: Iterable[CancellationSnapshot] = ()) -> None:
        self._snapshots: dict[tuple[str, str, str], CancellationSnapshot] = {}
        self._lock = Lock()
        for snapshot in snapshots:
            self.put_snapshot(snapshot)

    def put_snapshot(self, snapshot: CancellationSnapshot) -> None:
        """Set trusted local fixture/backend data; never expose this as a client command."""
        validate_cancellation_snapshot(snapshot)
        key = (snapshot.session_id, snapshot.customer_id, snapshot.order_id)
        with self._lock:
            self._snapshots[key] = snapshot

    def get_snapshot(self, session_id: str, customer_id: str, order_id: str) -> CancellationSnapshot | None:
        if any(not isinstance(value, str) or not value.strip() for value in (session_id, customer_id, order_id)):
            raise ValueError("A trusted snapshot scope and order identifier are required")
        with self._lock:
            return self._snapshots.get((session_id, customer_id, order_id))
