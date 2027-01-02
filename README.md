# AI Customer Support Agent

This project models a customer-support demo using **synthetic** sessions, customers, and orders. A demo session has an expiration time and its own customer and order scope. The backend validates the session before looking up orders, so one session cannot read another session's orders.

A delivery-delay condition compares an order's estimated delivery time (ETA) with a configurable time threshold. The current demo session creator makes two synthetic headphone orders, with ETAs 48 and 72 hours after creation. At a 48-hour threshold measured from creation, the condition is `NOT_MET` for the first order (exactly on the boundary) and `MET` for the second. A future workflow is intended to use such conditions when proposing and confirming cancellations and synthetic refunds; no cancellation or refund processing exists yet, and no real payments or refunds are made.

## Implemented now

- Python domain models and a pure delivery-condition evaluator with deterministic tests.
- A pure preliminary cancellation-eligibility evaluator for explicit synthetic order, payment, refund, and delivery facts. It checks the original delivery threshold, forecast freshness, a full MXN capture, and order status. It is a domain function, with no cancellation endpoint or writes.
- Internal preparation of immutable cancellation proposals from explicit backend snapshots. It binds the order/payment versions, session/customer scope, conversation, original deadline, and a lifetime capped at ten minutes or session expiration.
- Process-local proposal storage and a session-validated lifecycle service. One proposal is active per scoped conversation. Replacement invalidates its predecessor, expiration is checked by the clock, and decline is terminal. The service loads facts from an injected snapshot repository and has no HTTP route.
- In-memory and DynamoDB cancellation snapshot repositories. The DynamoDB adapter reads the scoped order and payment summary together, checks their associations, and requires explicit statuses, amounts, and versions. Existing M2 order seeds and session creation do not provision these M3 fields or payment records.
- Preliminary proposal revalidation against current backend facts and versions. It rejects closed or expired proposals and invalidates stale or newly ineligible ones by reference and expected version. A refreshed observation of the same ETA is allowed when still fresh. This check does not execute or reserve cancellation.
- Secure generation of opaque session references; session creation with an injected clock and configurable lifetime, separate synthetic session/customer IDs, and two scoped orders.
- In-memory session creation and order lookup, plus a DynamoDB session-creation adapter that conditionally writes a digest-keyed session and both orders in one transaction when given a client. Raw references are not stored in DynamoDB session lookup keys.
- Session expiration validation and scoped order retrieval/listing through in-memory and DynamoDB repositories. DynamoDB Local seed scripts create a fixed synthetic dataset for development; opt-in integration tests check both seeded reads and atomic creation in disposable test tables.
- Dependency-injected local HTTP API v2 adapters for session creation, session reads, order lists, and individual order reads. `compose_session_api` connects the list route when both an order repository and a page token store are provided. Every page validates the session, and opaque continuation tokens are bound to the session, customer, page size, and expiration.
- An offline order walkthrough through the composed API, plus GitHub Actions jobs for offline tests and DynamoDB Local integration tests.

## Planned, not implemented

- A public HTTP endpoint, a deployed Lambda handler, and a React user interface. The existing composition accepts event dictionaries locally and does not start a server.
- AI integration for customer-support interactions.
- M3 order/payment provisioning, durable DynamoDB proposal storage, conversation authorization, confirmation handling, and synthetic refund processing/reconciliation. Local proposal management does not execute an order cancellation or refund.
- Deployment infrastructure, production session provisioning, session-creation limits, and lifecycle cleanup. The DynamoDB creation adapter is not an HTTP endpoint and does not create a client or deploy resources.

See `docs/data-model.md` for proposed access patterns and open design questions; proposals there are not necessarily implemented.

See `docs/api-contract.md` for the current local routes, JSON representations, and error behavior. Page tokens are stored in memory in one process and disappear on restart. Session creation has no admission controls or rate limiting. Public deployment and distributed pagination remain planned.

See `docs/cancellation-rules.md` for the preliminary cancellation policy and the application, persistence, and confirmation steps still to implement.

## Local development

Run these commands from the repository root. Python 3 with `venv`, pip, and Docker with the Compose plugin are required. The scripts explicitly target DynamoDB Local at `http://127.0.0.1:8000` with placeholder credentials; they are **not** AWS deployment commands.

Create and activate a virtual environment, then install runtime and test dependencies:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r requirements-dev.txt
```

Run the offline order walkthrough from the repository root with the prepared virtual environment.

```sh
.venv/bin/python -m scripts.demo_order_lookup
```

The command creates two isolated in-memory sessions and calls the same local API composition used by the tests. It reads two order pages, retrieves the selected order, checks that foreign and missing orders both return 404, and advances the clock to check that expired and unknown sessions both return 401. It prints a JSON summary and exits with a nonzero status if a step fails. Session references, continuation tokens, and internal session/customer IDs stay out of the summary. Each run starts with fresh in-memory data and needs no Docker or network connection.

The walkthrough fixes the clock at `2027-01-01T12:00:00Z` for creation and the initial request. It evaluates the existing delivery-condition function on the returned estimates with a 48-hour threshold.

| Synthetic order | ETA from the scenario start | Delivery decision |
| --- | --- | --- |
| Headphones A | Exactly 48 hours | `NOT_MET` |
| Headphones B | 72 hours | `MET` |

This clock makes the boundary reproducible. In other callers, a request made after session creation has a later reference time. The walkthrough covers lookup and delivery conditions. Cancellation, refunds, and AI remain planned.

Start DynamoDB Local and prepare the synthetic `Shop` table. Run the seed scripts in the order shown:

```sh
docker compose up -d dynamodb-local
python scripts/init_shop.py
python scripts/seed_shop_orders.py
python scripts/seed_shop_sessions.py
```

Run the offline suite without connecting to DynamoDB Local, or opt in to the integration tests once the local database is started and seeded:

```sh
env -u RUN_DYNAMODB_LOCAL .venv/bin/python -m pytest -v
RUN_DYNAMODB_LOCAL=1 .venv/bin/python -m pytest -v
```

Stop the local database when finished:

```sh
docker compose down
```

The Compose service runs DynamoDB Local **in memory**: its data is lost when the container stops. Re-run initialization and both seed scripts after restarting it. The fixed session references in `scripts/seed_shop_sessions.py` are predictable synthetic test values, **never production credentials**; do not use them in a public deployment. Do not log real session references or use real customer, payment, or financial data.

Cancellation snapshot integration tests provision explicit synthetic M3 order/payment rows only in disposable test tables. The existing `Shop` seed scripts and demo session creator still produce M2 read-only orders. Those orders remain readable through the order API but cannot supply cancellation facts. See `docs/data-model.md` for the implemented M3 read schema.
