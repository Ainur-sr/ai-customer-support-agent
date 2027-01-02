# Preliminary cancellation eligibility

`backend/domain/cancellation_eligibility.py` implements the first domain step of confirmed cancellation. It evaluates an immutable `CancellationFacts` snapshot and returns `CancellationEligibility` with a reason code. It performs no writes, network requests, session validation, or confirmation handling.

The existing order-read model does not contain payment, order-status, or forecast-quality fields. That model and its API responses remain unchanged. `CancellationProposalService` loads an authorized order/payment snapshot from an injected `CancellationSnapshotRepository`. The pure domain functions still accept explicit snapshots for internal use. A positive result is a preliminary business decision and does not authorize a cancellation or a refund.

The evaluator takes the original request time, the time of this check, and an integer threshold from 1 to 720 hours. All supplied timestamps must be timezone-aware. It converts times to UTC and reuses `evaluate_delivery_delay` for the strict delivery comparison. The check time must be at or after the original request. Pausing or asking for clarification does not move the original deadline.

The supported policy follows the synthetic shop design.

- The entire order is in `PROCESSING`.
- Exactly one payment is `CAPTURED` for the positive full order total.
- Both order and payment currencies are MXN. Amounts use integer minor units.
- There is no prior or pending refund. Either a positive refund count or a positive refunded amount blocks a new obligation.
- ETA has `EXACT` quality, is after the check time, and has an observation timestamp. An observation up to five minutes old is accepted. A future observation is invalid.
- ETA is strictly later than the original request time plus the threshold. Equality does not qualify.

Every snapshot field is required, including the payment/refund counts. Unknown statuses can be represented explicitly as `UNKNOWN`. The evaluator does not infer `PROCESSING`, a full capture, or the absence of refunds from missing fields. An absent ETA or observation is represented by `None`.

| Result reason | Meaning |
| --- | --- |
| `ELIGIBLE` | All checks passed. The result includes the full captured amount and MXN currency. |
| `ALREADY_CANCELLED` | The order is already cancelled. An application service must find the existing operation before considering a response to a retry. |
| `ORDER_NOT_CANCELLABLE` | The status is shipped, delivered, unknown, or otherwise outside `PROCESSING`. |
| `EXISTING_REFUND` | A refund exists or has already reduced the payment. The evaluator does not create or recover an operation. |
| `PAYMENT_REVIEW` | The payment count, status, amount, or currency is outside the supported policy. |
| `DELIVERY_UNKNOWN` | ETA, its observation, or exact quality is unavailable. |
| `DELIVERY_INVALID` | The observation is in the future or ETA is at or before the check time. |
| `DELIVERY_STALE` | The observation is more than five minutes old. |
| `CONDITION_NOT_MET` | A valid fresh ETA is at or before the original deadline. |

All denied results omit the refundable amount and currency. Inputs are validated before selecting a reason. Invalid fact containers, empty text fields, invalid timestamps, invalid thresholds, negative or noninteger amounts/counts, booleans used as numbers, and refunded amounts exceeding the captured amount raise `ValueError`. Valid but unsupported payment states return `PAYMENT_REVIEW`.

If several business checks fail, reasons are selected in a fixed order. Order state comes first, followed by existing refunds, payment eligibility, delivery availability/validity/freshness, and the delivery condition. This order does not bypass input validation.

Deterministic tests cover the 48-hour boundary and one second on either side, another threshold, the original deadline after a pause, payment and order exclusions, refund exclusions, the five-minute freshness boundary, different UTC offsets, a daylight-saving fallback, and invalid inputs. Existing session/order API and DynamoDB behavior are covered by their separate tests.

`backend/domain/cancellation_proposal.py` adds internal preparation of an immutable, unsaved proposal. `prepare_cancellation_proposal` takes a `CancellationSnapshot`, a previously validated `Session`, the authorized conversation ID, the original request time, the preparation time, and the threshold. It returns `CancellationPreparation`. An eligible result includes a proposal. A denied result preserves the eligibility reason, has no proposal, and allocates no proposal reference.

The snapshot requires explicit session/customer, order, product, payment, and original-method identifiers, the cancellation facts, order/delivery/payment versions, and a policy version. Record versions are nonnegative integers, excluding booleans. The policy version is a nonempty string. The function rejects a snapshot outside the supplied session/customer scope and rejects preparation at or after session expiration. It does not resolve bearer credentials or prove conversation ownership. The service validates credentials and snapshot scope, and the DynamoDB adapter verifies stored order/payment associations. Conversation authorization remains unimplemented and must be supplied before exposing these operations publicly.

Preparation reuses the eligibility evaluator. It retains the original request and threshold and stores the absolute delivery deadline in UTC. The proposal also contains the fixed `CANCEL_ORDER` action and the snapshot, including amount, currency, ETA, original payment method, and versions. All stored timestamps are normalized to UTC. The existing read-only order model is unchanged, and no status, payment, or version defaults are invented for its records.

The proposal expires ten minutes after preparation or at session expiration, whichever is earlier. A pause before preparation does not extend the delivery deadline. The proposal reference is generated with `secrets.token_urlsafe(32)` only after all checks pass. Default object representations omit that reference and the internal session, customer, conversation, payment, and original-method identifiers. A future public representation must select its display fields explicitly.

The snapshot and its nested facts are frozen. Later replacement of a source snapshot does not alter what was proposed. Preliminary revalidation now compares these versions and facts with a trusted current snapshot. Rechecking them atomically while executing a confirmed cancellation remains planned.

The pure preparer still produces a new unsaved object on each successful call. `CancellationProposalService` provides local prepare, get, decline, invalidate-current, and revalidate operations. It validates the presented session reference before every operation and derives the session/customer scope from that validation. Preparation stores a matching `OPEN` proposal before returning it. If preparation is denied or the selected order is absent, the previous active proposal in that conversation is invalidated. A missing order returns `None`. Source failures propagate without creating a proposal or treating the order as absent.

The internal service constructor requires an injected snapshot repository. `prepare(session_reference, order_id, conversation_id, requested_at, threshold_hours)` accepts an order identifier. `revalidate(session_reference, conversation_id, proposal_ref)` derives the order identifier from the stored proposal. Neither method accepts a snapshot argument. Both read current backend facts after session validation and verify the returned scope. Closed or missing proposals are rejected before accessing the snapshot source. Conversation ownership remains a caller responsibility.

`InMemoryCancellationSnapshotRepository` holds immutable scoped snapshots and supports explicit trusted local data updates. `DynamoDBCancellationSnapshotRepository` takes an injected low-level client, table name, and server-configured policy version. It reads the order and its `PAYMENT_BY_ORDER` summary in one `TransactGetItems` call using exact session/customer keys, with no `Scan`. It verifies both records' keys and identifiers before constructing a snapshot. It creates no client and performs no writes. See [the M3 read schema](data-model.md#implemented-m3-cancellation-snapshot-reads) for required fields and timestamp handling.

An absent scoped order returns `None`, regardless of an orphan payment. An existing order with absent, incomplete, or inconsistent payment data raises `CancellationSnapshotUnavailableError`, as do malformed records and known transport failures. No status, captured amount, zero-refund count, or version is inferred from missing fields. Existing M2 seeds and session creation remain unchanged and cannot supply these facts. A source error during revalidation produces no valid result and does not close the proposal as if its order were missing. Its state is checked again on a later request or at expiration.

The adapter takes the policy version from trusted server configuration, not a client or a DynamoDB policy item. The payment counts and refund totals are explicit backend summary fields. They do not establish full-refund uniqueness or provider reconciliation. Concurrent execution and policy changes still require an atomic confirmation design.

`CancellationProposalRepository` defines the storage port. `InMemoryCancellationProposalRepository` implements it for local use with an injected clock and a lock. A new record starts in `OPEN` with version 1. Every terminal transition advances the record version once. This version is separate from the order, delivery, payment, and policy versions in the frozen snapshot.

| Proposal state | Local behavior |
| --- | --- |
| `OPEN` | One active proposal per session/customer/conversation. A later valid proposal atomically invalidates the previous one in that context. |
| `DECLINED` | Customer declined cancellation. A repeated decline returns the same state/version and does not change an order or payment. |
| `EXPIRED` | The clock is at or after the proposal expiration. Reads and decline attempts enforce this boundary. |
| `INVALIDATED` | A replacement or explicit conversation invalidation closed the proposal. Later decline attempts leave it unchanged. |

Terminal records are retained for the lifetime of the in-memory repository. Saving the identical proposal again returns its current state and cannot reopen it. Reusing the same session/customer-scoped reference with changed data raises `CancellationProposalConflictError` before changing an active proposal. New expired or future-created proposals are rejected. A conflicting or failed replacement does not invalidate the current proposal. A missing proposal, a foreign session/customer scope, or a different conversation returns `None` on get and decline. The service blocks access after session expiration even if the proposal record remains in memory.

The record and active-proposal index change under one process-local lock. Tests cover concurrent replacements and a decline racing with replacement. These checks do not establish DynamoDB transaction semantics or distributed safety. No durable storage, automatic cleanup, or capacity policy is implemented. Restarting the process loses proposals, states, and retry bindings.

Preparation request/event deduplication is still unimplemented. Repeating the service's prepare call normally creates a new reference and replaces the prior proposal. An identical repository save is a narrower retry guarantee. No HTTP route is connected to this service. A future application must invalidate the active proposal when a new conversation event changes intent, and confirmation must read its current state and versions again. Returning a proposal does not guarantee it remains open after a concurrent event.

`revalidate_cancellation_proposal` checks proposal timing and compares the frozen snapshot with the current one. Session/customer and order identifiers must match. Changed order, delivery, payment, or policy versions make an otherwise eligible proposal stale. Changed payment identity, original payment method, product, amount, or ETA also makes it stale even if the caller did not advance a version. A different observation timestamp is allowed when the same ETA is still exact and fresh. The original request time and threshold continue to define the deadline.

| Revalidation reason | Meaning |
| --- | --- |
| `VALID` | Current facts still match and qualify. The service includes the observed proposal record version. |
| `NOT_FOUND` | Missing reference, unavailable session/customer/conversation scope, or absent current order after session authentication. An absent order invalidates the referenced open proposal. |
| `NOT_OPEN` | The proposal was declined or invalidated. |
| `EXPIRED` | The proposal reached its expiration boundary, including during the check. |
| `STALE_PROPOSAL` | Versions or proposed facts changed. No updated refund amount is returned with the old proposal. |
| `NOT_ELIGIBLE` | Current facts fail a business rule. The result contains the eligibility reason without a refund amount. |

The service checks stored state before reading current facts and rereads the record before returning a valid result. A stale or newly ineligible proposal, or one whose order is now absent, is closed through targeted `invalidate`, bound to its exact reference and expected record version. The repository requires `OPEN` and the expected positive integer version under its lock. A delayed check of an older proposal cannot invalidate a replacement. If the state changed during evaluation, the service reports the current unavailable state. Storage failures or an invalidation that cannot be verified fail without a valid result.

This is a preliminary check. It does not accept customer consent, reserve a proposal, consume it, cancel an order, or create a refund obligation. A concurrent change can happen after the check returns. Future execution must atomically check the proposal state/version and the authoritative order, delivery, payment, and policy versions again while committing cancellation and its refund obligation. A valid result alone is not permission to perform those writes.

M3 order/payment provisioning, conversation authorization, durable DynamoDB proposal storage, confirmation/consumption, atomic confirmation revalidation, transactional cancellation, request idempotency, outbox events, and refund processing remain planned. Possessing a proposal object or its reference is not evidence of consent and must not execute an operation.
