"""Run an offline order-lookup walkthrough through the composed local API."""

import json
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from backend.domain.delivery_condition import evaluate_delivery_delay
from backend.order_page_token_store import InMemoryOrderPageTokenStore
from backend.session_api import compose_session_api
from backend.session_creation import InMemorySessionCreationStorage


class DemoClock:
    """Keep the scenario deterministic and advance only for expiration."""

    def __init__(self) -> None:
        self.instant = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.instant


def _event(method: str, path: str, reference: str | None = None, query: str = "") -> dict:
    event = {"requestContext": {"http": {"method": method}},
             "rawPath": path, "rawQueryString": query}
    if reference is not None:
        event["headers"] = {"X-Demo-Session": reference}
    if method == "POST":
        event["body"] = "{}"
    return event


def _request(handle: Callable[..., dict[str, Any]], event: dict, expected_status: int) -> dict:
    response = handle(event)
    if response["statusCode"] != expected_status:
        raise RuntimeError("The local API returned an unexpected status")
    return json.loads(response["body"])


def run_demo() -> dict[str, Any]:
    """Exercise real local handlers and return only the safe display fields."""
    clock = DemoClock()
    requested_at = clock.now()
    storage = InMemorySessionCreationStorage()
    handle = compose_session_api(
        storage, storage, clock, timedelta(minutes=30), order_repository=storage,
        page_token_store=InMemoryOrderPageTokenStore(clock, timedelta(minutes=5), 10),
    )
    created = _request(handle, _event("POST", "/api/sessions"), 201)
    reference = created["sessionReference"]
    _request(handle, _event("GET", "/api/session", reference), 200)

    first = _request(handle, _event("GET", "/api/orders", reference, "limit=1"), 200)
    token = first["nextPageToken"]
    if not isinstance(token, str) or len(first["orders"]) != 1:
        raise RuntimeError("Expected the first of two order pages")
    last = _request(handle, _event("GET", "/api/orders", reference, f"limit=1&pageToken={token}"), 200)
    if last["nextPageToken"] is not None or len(last["orders"]) != 1:
        raise RuntimeError("Expected the final order page")
    orders = first["orders"] + last["orders"]
    if orders[0]["orderId"] == orders[1]["orderId"]:
        raise RuntimeError("Expected two distinct orders")
    selected = _request(handle, _event("GET", f'/api/orders/{orders[1]["orderId"]}', reference), 200)
    if selected != orders[1]:
        raise RuntimeError("The selected order differs from the listed order")

    other = _request(handle, _event("POST", "/api/sessions"), 201)
    other_page = _request(handle, _event("GET", "/api/orders", other["sessionReference"]), 200)
    foreign_id = other_page["orders"][0]["orderId"]
    foreign = _request(handle, _event("GET", f"/api/orders/{foreign_id}", reference), 404)
    missing = _request(handle, _event("GET", "/api/orders/synthetic-missing-order", reference), 404)
    if foreign != missing:
        raise RuntimeError("Foreign and missing order responses differ")

    displayed_orders = []
    for order in orders:
        eta = datetime.fromisoformat(order["deliveryEstimate"])
        displayed_orders.append({
            "product": order["product"], "deliveryEstimate": order["deliveryEstimate"],
            "deliveryCondition": evaluate_delivery_delay(requested_at, eta, 48).value,
        })

    clock.instant = datetime.fromisoformat(created["expiresAt"])
    expired = _request(handle, _event("GET", "/api/orders", reference, f"limit=1&pageToken={token}"), 401)
    unknown = _request(handle, _event("GET", "/api/orders", "synthetic-unknown-reference"), 401)
    if expired != unknown:
        raise RuntimeError("Expired and unknown session responses differ")

    return {
        "mode": "in-memory", "syntheticData": True,
        "requestedAt": requested_at.isoformat().replace("+00:00", "Z"),
        "thresholdHours": 48, "sessionCreationStatus": 201,
        "sessionReadStatus": 200, "orderPageStatuses": [200, 200],
        "orders": displayed_orders, "selectedProduct": selected["product"],
        "selectedOrderStatus": 200, "foreignOrderStatus": 404,
        "missingOrderStatus": 404, "expiredSessionStatus": 401,
        "unknownSessionStatus": 401,
    }


def main() -> int:
    """Print the walkthrough without bearer references, page tokens, or scope IDs."""
    try:
        report = run_demo()
    except Exception:
        print("Local order walkthrough failed. Run the offline tests for details.", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
