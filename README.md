# AI Customer Support Agent

This project models a customer-support demo using **synthetic** sessions, customers, and orders. A demo session has an expiration time and its own customer and order scope. The backend validates the session before looking up orders, so one session cannot read another session's orders.

A delivery-delay condition compares an order's estimated delivery time (ETA) with a configurable time threshold. The current demo session creator makes two synthetic headphone orders, with ETAs 48 and 72 hours after creation. At a 48-hour threshold measured from creation, the condition is `NOT_MET` for the first order (exactly on the boundary) and `MET` for the second. A future workflow is intended to use such conditions when proposing and confirming cancellations and synthetic refunds; no cancellation or refund processing exists yet, and no real payments or refunds are made.

## Implemented now

- Python domain models and a pure delivery-condition evaluator with deterministic tests.
- Secure generation of opaque session references; session creation with an injected clock and configurable lifetime, separate synthetic session/customer IDs, and two scoped orders.
- In-memory session creation and order lookup, plus a DynamoDB session-creation adapter that conditionally writes a digest-keyed session and both orders in one transaction when given a client. Raw references are not stored in DynamoDB session lookup keys.
- Session expiration validation and scoped order retrieval/listing through in-memory and DynamoDB repositories. DynamoDB Local seed scripts create a fixed synthetic dataset for development; opt-in integration tests check both seeded reads and atomic creation in disposable test tables.

## Planned, not implemented

- An HTTP API and a React user interface.
- AI integration for customer-support interactions.
- A cancellation proposal/confirmation workflow and synthetic refund processing/reconciliation. These are designs, not executable operations.
- Deployment infrastructure, production session provisioning, session-creation limits, and lifecycle cleanup. The DynamoDB creation adapter is not an HTTP endpoint and does not create a client or deploy resources.

See `docs/data-model.md` for proposed access patterns and open design questions; proposals there are not necessarily implemented.

## Local development

Run these commands from the repository root. Python 3 with `venv`, pip, and Docker with the Compose plugin are required. The scripts explicitly target DynamoDB Local at `http://127.0.0.1:8000` with placeholder credentials; they are **not** AWS deployment commands.

Create and activate a virtual environment, then install runtime and test dependencies:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -r requirements-dev.txt
```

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
