# Initial HTTP API contract (proposal; local adapters only)

This document proposes the first customer-facing HTTP routes under `/api` for a planned CloudFront origin access control (OAC) and AWS_IAM-protected Lambda Function URL architecture. Local, dependency-injected HTTP API v2-style adapters exist for `POST /api/sessions`, `GET /api/session`, and `GET /api/orders/{orderId}` (the latter only when an order repository is injected); there is no deployed endpoint, browser client, CloudFront integration, public session creation, public pagination, rate limiter, or admission/Limits store. The implemented Python services create isolated synthetic sessions, validate a session's expiration, and read orders only within its validated session/customer scope. This contract is not a deployment or a promise of availability. All examples are synthetic; timestamps are ISO 8601 UTC instants, and other JSON field names and HTTP status mappings below remain proposed API representations.

**Deployment gate:** Public session creation must remain disabled until creation and per-session limits, their durable admission store, and deployment/cost/security safeguards are implemented and verified. The existing in-memory storage is local-only; the DynamoDB creation adapter requires an injected client and is not a public endpoint. Do not enable creation simply because a storage adapter exists.

**Local session dispatcher:** A dependency-injected dispatcher passes HTTP API v2-style `POST /api/sessions` and `GET /api/session` events unchanged to their existing adapters, and `GET /api/orders/{orderId}` when an `OrderService` is supplied. `GET /api/orders` remains unimplemented: bounded pagination and page tokens are not available. Unsupported method/path pairs return `404` with `{"error":{"code":"NOT_FOUND","message":"Not found."}}`; malformed event structure returns `400` with `{"error":{"code":"INVALID_REQUEST","message":"Invalid request."}}`. Both dispatcher errors use `Content-Type: application/json` and `Cache-Control: no-store` without disclosing request data. The dispatcher has no server, Lambda entry point, admission controls, or rate limiting and must not be published.

**Local composition:** `compose_session_api(storage, repository, clock, lifetime, order_repository=None)` constructs the existing creation and validation services from injected dependencies and returns a callable accepting `(event, context=None)` for local tests. When an `OrderRepository` is injected, it constructs an `OrderService` with the same `SessionValidationService` instance used by `GET /api/session` and enables the single-order route; otherwise that route returns the dispatcher's generic 404. Injected session and order adapters must refer to the same underlying demo data; composition does not verify this automatically. The callable delegates to the dispatcher; it is not a deployed Lambda entry point or a public endpoint. It adds no admission controls or rate limiting and must not be exposed publicly.

## Common authentication and representation rules

- **Proposed API decision (not deployed):** For every session-dependent read, the client sends `X-Demo-Session: <opaque-session-reference>` over HTTPS. The placeholder is not a usable credential. CloudFront must forward `X-Demo-Session` to the Lambda Function URL origin; forwarding and Lambda receipt still need end-to-end verification. With CloudFront OAC signing requests to an AWS_IAM-protected Lambda Function URL, `Authorization` is needed for AWS request signing and cannot be assumed to carry the application's reference unchanged. The custom header is for application authentication, not AWS signing. Creation requires no existing session reference; its own admission controls are required before publication.
- The reference is a **bearer credential**: possession grants access while the session is valid. Protect it in transit (HTTPS only) and at rest, including in browser storage and backups; avoid exposing it to third-party scripts. Never put it in a URL, query string, page token, error, log, trace, analytics event, or AI prompt. Redact `X-Demo-Session` at CloudFront/ingress and in application logs and traces. Only the creation response contains a newly issued reference; never echo it on session reads or errors. Browser delivery and storage remain open; an HttpOnly cookie is an alternative, not the chosen transport, and would require a separate CSRF design for future state-changing requests.
- **No caching:** Apply `Cache-Control: no-store` to every API response, including success, error, and session-data responses, and configure CloudFront to disable API response caching (including errors) for `/api/*`. Verify the behavior end-to-end; the header alone is not the deployment configuration.
- On every read, validate the presented reference and expiration before obtaining the trusted internal scope. An unknown and an expired reference must produce the *same* external status, body, and `WWW-Authenticate` challenge, without revealing which occurred. Expiration is enforced at or after `expiresAt`, not by eventual database TTL. A missing/malformed `X-Demo-Session` header also receives the generic authentication error below. Internal session/customer IDs, reference digests, database keys, stack traces, and storage error details never appear in responses.
- **Project-specific 401 scheme:** The local session-read adapter returns `WWW-Authenticate: DemoSession realm="demo"`. `DemoSession` is a project-specific scheme, not OAuth or a registered standard. The client must explicitly send its reference in `X-Demo-Session`; a browser must not be assumed to populate that custom header automatically after receiving the challenge. Unknown and expired references receive identical status, JSON body, and challenge. Browser delivery and storage of the reference remain unresolved.
- `orderId` is a public order identifier, not proof of ownership. Never accept session or customer IDs from callers as an authorization scope. A missing order and an order in another session/customer scope get the *same* not-found status and body. A present order with an unknown delivery estimate remains a successful order response: `deliveryEstimate: null`, not 404. This corresponds to the existing optional `Order.delivery_estimate`; it does not promise a separate delivery resource or delivery status.
- Use `Content-Type: application/json` for JSON bodies. Proposed errors use `{"error":{"code":"CODE","message":"Safe message."}}`. The examples below are complete response bodies; do not include caller input or backend exception text in them. A 503 for a failed lookup, malformed stored data, or unavailable limiting infrastructure is not a 401 or 404. No response may disclose whether a session or order exists in another scope.

## `POST /api/sessions` — create a synthetic demo session

- **Implementation status:** A local HTTP API v2-style adapter accepts an event and injected `SessionCreationService`; it has no server, Lambda handler, AWS client, or public endpoint. It implements 201, generic 400, and generic 503 responses. Admission, rate limiting, and 429 remain proposed. Keep public access disabled until admission controls and deployment safeguards are implemented and verified.
- **Authentication:** No existing session reference required. Server-side source/global creation admission is required before provisioning; not implemented. This route must remain disabled to the public until the deployment gate above is met.
- **Request:** Required UTF-8 JSON body parsing to exactly an empty object `{}` (surrounding JSON whitespace is allowed); plain text or valid standard base64 when `isBase64Encoded` is true. Reject missing, malformed, non-object, non-empty, invalid-base64, or oversized bodies and unexpected query parameters with the same generic 400, without calling the creator. The local limit is **4,096 bytes of the original request body**: plain JSON is measured in UTF-8 bytes before parsing; for a base64-encoded event body the adapter rejects fields longer than 5,464 ASCII characters before decoding, then checks the decoded body against 4,096 bytes before UTF-8 validation and parsing. A 5,464-character base64 field can encode either 4,096 or 4,097 bytes; only the former is within the decoded-body limit. This local 400 does not impose an AWS ingress limit or control CloudFront traffic or AWS costs. A future 4 KiB AWS ingress limit and its possible 413 response must be implemented and verified separately. No client-supplied session/customer IDs, order data, expiration, or lifetime. The lifetime is positive and configured server-side. In the planned CloudFront OAC + Lambda Function URL integration, the client must send `x-amz-content-sha256` on POST, calculated over the **exact request-body bytes sent** (including the bytes of `{}` for this example); this is a future integration requirement, not validated locally. The browser must not receive AWS signing credentials or sign AWS requests; CloudFront OAC handles origin request signing.
- **Success:** `201 Created` only after the service reports successful creation of the session and both scoped synthetic headphone orders. The local adapter calls `create_session_details()` once and returns only its reference and UTC `expiresAt`; the reference is intentionally returned in the success response, never in errors or logs. This illustrative placeholder is **not** a real token. All responses include `Content-Type: application/json` and `Cache-Control: no-store`.

```json
{"sessionReference":"<newly-issued-opaque-reference>","expiresAt":"2027-02-01T14:00:00Z"}
```

| Status | Case | Example JSON response |
| --- | --- | --- |
| `400` | Invalid or oversized body, unsupported fields, or unexpected query parameters (local adapter). | `{"error":{"code":"INVALID_REQUEST","message":"Invalid request."}}` |
| `429` | Proposed per-source or global creation cap reached. | `{"error":{"code":"RATE_LIMITED","message":"Request limit reached."}}` |
| `503` | Public creation disabled until safeguards are verified. | `{"error":{"code":"CREATION_UNAVAILABLE","message":"Demo session creation is unavailable."}}` |
| `503` | Proposed Limits store unavailable or admission outcome uncertain; fail closed. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |
| `503` | Session provisioning/storage failed or its outcome is uncertain; local adapter does not retry or disclose error details. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |

Do not claim idempotent creation, automatically retry an uncertain write, or promise to recover a reference after a lost response. A 503 does not prove no session was created. The current creator propagates storage failures; it has no recovery protocol for an ambiguous transaction outcome. Retrying may create a distinct session; safe retry policy is unresolved.

## `GET /api/session` — read the current session

- **Implementation status:** A local HTTP API v2-style adapter accepts an event and injected `SessionValidationService`; it has no server, Lambda handler, AWS client, or public endpoint. It implements the 200, 400, 401, and generic 503 cases below. Rate limiting and 429 are planned, not implemented. This adapter alone is unsafe to publish; keep public access disabled until admission controls and deployment safeguards are implemented and verified.
- **Authentication:** Required `X-Demo-Session: <opaque-session-reference>`; validate on every call.
- **Request:** No query parameters or non-empty body; an absent, null, or empty-string body is accepted. Any non-empty body (including whitespace-only or base64-encoded text) or malformed non-string body is rejected without decoding it. The session is determined exclusively by the validated bearer reference; authentication takes precedence over request validation.
- **Success:** `200 OK`. `expiresAt` comes from the current `Session.expires_at` field. `current` is a proposed representation of the validated session, not an existing model field.

```json
{"current":true,"expiresAt":"2027-02-01T14:00:00Z"}
```

| Status | Case | Example JSON response |
| --- | --- | --- |
| `400` | Unexpected query parameters, a non-empty body, or a malformed request body. | `{"error":{"code":"INVALID_REQUEST","message":"Invalid request."}}` |
| `401` | Missing/malformed, unknown, or expired bearer reference (unknown and expired have identical status, body, and `WWW-Authenticate: DemoSession realm="demo"`). | `{"error":{"code":"SESSION_UNAVAILABLE","message":"Session unavailable."}}` |
| `429` | Proposed per-session API cap reached. | `{"error":{"code":"RATE_LIMITED","message":"Request limit reached."}}` |
| `503` | Proposed Limits store unavailable; fail closed for metered access. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |
| `503` | Session lookup unavailable or stored record invalid. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |

## `GET /api/orders` — list the current session's orders

- **Authentication:** Required `X-Demo-Session: <opaque-session-reference>`; revalidate on **every page**. Only the validated session/customer scope may be queried.
- **Request:** Optional `limit` (proposed positive integer, maximum 50, default 20) and `pageToken` (proposed opaque continuation token); no body. Reject malformed, out-of-range, expired, tampered, or mismatched tokens with 400, never use a caller-supplied database key. Use a bounded server-side page size and deterministic ordering by `orderId` (not creation time); return `nextPageToken: null` at the end. The token must be bound to the validated session **and** customer scope, route, ordering, `limit`, and other relevant query parameters; a token from another session or a changed query must not traverse another scope. Integrity protection alone prevents modification but does **not** hide token contents. The public token must not disclose internal session/customer IDs, database keys, or the session reference; a random opaque server-side token is one possible design. Token encoding, confidentiality, expiry, and key rotation remain undecided.
- **Success:** `200 OK`. `orders` is empty for an authorized session with no orders. `nextPageToken` is an opaque continuation token only when more results exist; the example below shows the final page (`null`). Each item exposes only `orderId`, `product`, and `deliveryEstimate` (nullable); never expose internal scope or keys.

```json
{"orders":[{"orderId":"synthetic-headphones-a-example","product":"Synthetic headphones A","deliveryEstimate":"2027-02-03T12:00:00Z"},{"orderId":"synthetic-headphones-b-example","product":"Synthetic headphones B","deliveryEstimate":"2027-02-04T12:00:00Z"}],"nextPageToken":null}
```

The current in-memory repository sorts and returns all orders; `DynamoDBOrderRepository.list_orders` reads **all** database pages and sorts the complete result. Internal bounded repository and `OrderService.read_order_page` operations exist; the latter returns an internal order-ID cursor, **not** a public token. `OrderService.read_order_page_with_token(session_reference, limit, page_token=None)` is an additional internal operation that validates the session on each call, resolves an optional opaque token for the validated scope and limit before reading orders, and returns orders plus an optional next token (never the internal cursor). It requires an injected `InMemoryOrderPageTokenStore`; existing service construction and methods remain available without it. The store binds tokens to trusted session/customer IDs and the limit, with expiration no later than the session. The store itself does not authenticate sessions: callers outside this service must validate before every issue and resolve. It is process-local and non-durable; tokens may disappear on restart and are not shared across instances. It is unsuitable for distributed or public deployment. No HTTP serialization or composition has been added: `GET /api/orders` and public pagination remain unimplemented; this route must not be exposed yet.

| Status | Case | Example JSON response |
| --- | --- | --- |
| `400` | Invalid `limit`, `pageToken`, or other query parameters. | `{"error":{"code":"INVALID_REQUEST","message":"Invalid request."}}` |
| `401` | Missing/malformed, unknown, or expired bearer reference; same body for unknown and expired. | `{"error":{"code":"SESSION_UNAVAILABLE","message":"Session unavailable."}}` |
| `429` | Proposed per-session API cap reached. | `{"error":{"code":"RATE_LIMITED","message":"Request limit reached."}}` |
| `503` | Proposed Limits store unavailable; fail closed for metered access. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |
| `503` | Session/order lookup failed or stored data is invalid. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |

## `GET /api/orders/{orderId}` — read one scoped order

- **Implementation status:** A standalone, dependency-injected local HTTP API v2-style adapter accepts an event and `OrderService`; the local dispatcher routes to it when an `OrderRepository` is injected through composition. Both normal order reads and authentication checks for invalid body/query use the same session validator within that service. There is no publicly deployed endpoint, server, Lambda handler, AWS client, admission control, or rate limiting; 429 remains proposed. Public deployment is out of scope.
- **Authentication:** Required `X-Demo-Session: <opaque-session-reference>`; validate before looking up the order in the trusted session/customer scope.
- **Request:** The local `orderId` rule is **1–128 ASCII letters, digits, underscores, or hyphens** (`[A-Za-z0-9_-]{1,128}`), as one literal path segment; percent-encoded paths are not decoded. No query parameters or non-empty body; an absent, null, or empty-string body is accepted. The reference itself must never appear in this path. For a syntactically valid path, authentication takes precedence over invalid body or query parameters.
- **Success:** `200 OK`. The adapter maps `Order.order_id`, `product`, and optional `delivery_estimate` to only the three public fields below, converting an aware estimate to UTC. Example with a known estimate:

```json
{"orderId":"synthetic-headphones-a-example","product":"Synthetic headphones A","deliveryEstimate":"2027-02-03T12:00:00Z"}
```

An existing order without an estimate still returns `200 OK` with `{"orderId":"synthetic-headphones-a-example","product":"Synthetic headphones A","deliveryEstimate":null}`. `null` means unknown, not that the order is missing.

| Status | Case | Example JSON response |
| --- | --- | --- |
| `400` | Invalid `orderId`, unexpected query parameters, or a non-empty/malformed GET body. | `{"error":{"code":"INVALID_REQUEST","message":"Invalid request."}}` |
| `401` | Missing/malformed, unknown, or expired bearer reference; same body and `WWW-Authenticate: DemoSession realm="demo"` challenge for unknown and expired. | `{"error":{"code":"SESSION_UNAVAILABLE","message":"Session unavailable."}}` |
| `404` | Order absent **or** owned by another session/customer; exactly the same response. | `{"error":{"code":"ORDER_NOT_FOUND","message":"Order not found."}}` |
| `429` | Proposed per-session API cap reached. | `{"error":{"code":"RATE_LIMITED","message":"Request limit reached."}}` |
| `503` | Proposed Limits store unavailable; fail closed for metered access. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |
| `503` | Session/order lookup failed or stored data is invalid. | `{"error":{"code":"SERVICE_UNAVAILABLE","message":"Service temporarily unavailable."}}` |

## Proposed limits and operational behavior (not implemented)

The planned Limits store in `docs/data-model.md` describes per-source and global creation admission and per-session API limits; no rate limiter, backing store, quotas, or window settings exist today. Admission must precede protected work. Return 429 only for a confirmed cap denial; if the limit store is unavailable or admission is uncertain, fail closed with the generic 503 rather than bypass limits. Proposed `Retry-After` behavior, quotas, counted routes, retry accounting, and handling of contention remain open. Also return a generic 503 for backend failures without leaking exceptions or presenting them as missing sessions/orders. This document does not define cancellation or refund routes.

## Unresolved design decisions

- How to deliver the newly created bearer reference to the browser, where/how to store it securely, and how to prevent disclosure through scripts, navigation, telemetry, and logs; rotation and revocation policy. An HttpOnly cookie remains an alternative requiring a separate CSRF design for future state-changing requests, not an implicit replacement for `X-Demo-Session`.
- Verify CloudFront forwarding of `X-Demo-Session` to the Lambda Function URL and uncached API responses end-to-end; clients must explicitly supply the custom header after the project-specific 401 challenge.
- Final public page-size bounds, distributed token storage or encoding/confidentiality (not merely integrity protection), session/query binding and expiry policy, and behavior when orders change between pages. Signing-key rotation applies only if a future design uses signed tokens; the local store does not.
- Session-creation retry behavior after timeout or ambiguous transaction outcome, and whether any eventual idempotency/recovery mechanism is appropriate; none is promised here.
- Final request validation rules (including `orderId` format), stable error mappings, quota/window values, `Retry-After` behavior, metered-route policy, and what safeguards are necessary before enabling public creation.
