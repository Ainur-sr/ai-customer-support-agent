# Preliminary cancellation eligibility

`backend/domain/cancellation_eligibility.py` implements the first domain step of confirmed cancellation. It evaluates an immutable `CancellationFacts` snapshot and returns `CancellationEligibility` with a reason code. It performs no writes, network requests, session validation, or confirmation handling.

The existing order-read model does not contain payment, order-status, or forecast-quality fields. This step keeps that model and its API responses unchanged. An application service that reads authorized order and payment records and builds the snapshot is still planned. Callers must obtain the facts from trusted backend records before using this evaluator. A positive result is a preliminary business decision and does not authorize a cancellation or a refund.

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

Confirmation proposals, version snapshots, order/payment persistence for these facts, session authorization at the application boundary, confirmation revalidation, transactional cancellation, idempotency, outbox events, and refund processing remain planned. These rules will need to be evaluated again against current records during confirmation.
