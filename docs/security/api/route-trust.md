# Product API trust matrix and offline admission

The source audit is pinned to website commit `33adaf75d7a64bd35b088840c5765b4d07af1e24`.
The Worker routes to shared handlers. Source shows guarded browser intake and
subscription, a token-based confirmation GET, payment-provider callbacks and
scheduler telemetry. The matrix below specifies the proposed offline policy and
synthetic request shapes. It describes allowed simulation intents separately
from observed product source behavior and installed enforcement.
[Pinned router](https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/worker/index.js) · [Product inventory](https://github.com/VJsTV/model/pull/74)

| Method | Path | Verified authority and origin | Quota, body limit and shape | Success and allowed intent |
| --- | --- | --- | --- | --- |
| `GET` | `/api/health` | Public | Public read, no body | 200 health metadata |
| `POST` | `/api/submit` | Browser challenge and exact origin | Intake, 4 KiB, submission ID and statement | 202 private human review case |
| `POST` | `/api/booking` | Browser challenge and exact origin | Intake, 4 KiB, request ID and statement | 202 private human review case |
| `POST` | `/api/partner` | Browser challenge and exact origin | Intake, 4 KiB, request ID and statement | 202 private human review case |
| `POST` | `/api/report` | Browser challenge and exact origin | Intake, 4 KiB, report ID and statement | 202 private human review case |
| `GET` | `/api/analytics` | Authorized operator | Analytics, no body | 200 aggregate read |
| `GET` | `/api/analytics/charts` | Authorized operator | Analytics, no body | 200 aggregate chart read |
| `POST` | `/api/subscribe` | Browser challenge and exact origin | Subscription, 2 KiB, subscription ID | 202 subscription draft |
| `GET` | `/api/subscribe/confirm` | Scoped confirmation proof | Subscription, confirmation ID query, no body | 200 confirmation intent |
| `OPTIONS` | `/api/checkout/create-session` | Exact origin | No body | 204 preflight |
| `POST` | `/api/checkout/create-session` | Browser challenge and exact origin | Checkout, 2 KiB, product ID | 202 server-priced checkout draft |
| `POST` | `/api/checkout/webhook` | Provider signature on original body, machine-only | Provider, 8 KiB, v1 event and order fields | 202 callback reconciliation intent |
| `GET` | `/api/stream/status` | Public | Public read, no body | 200 scheduler telemetry read |
| `OPTIONS` | `/api/stream/status` | Exact origin | No body | 204 preflight |
| `POST` | `/api/stream/heartbeat` | Scoped scheduler proof, machine-only | Scheduler, 2 KiB, channel ID and sequence | 202 telemetry intent |

Use trusted adapters for authentication, browser challenge validation and quota
state. Authentication for stateful and private routes binds principal, audience,
method, path, query and exact raw request bytes. `AuthenticatedRequest` represents
an already verified claim from that adapter. The SHA-256 request fingerprint binds
the checked request to the claim. Provider signature verification occurs before
payload decoding and uses provider-supported validation. The offline gate checks a
maximum five-minute evidence lifetime. Machine callbacks do not accept browser
origin claims. Human or browser authorization cannot stand in for a provider or
scheduler receipt. Scheduler credentials bind the assigned channel, and a
confirmation receipt binds the specific confirmation record. [Product form guard](https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/_lib/guard.js) · [Provider callback source](https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/api/checkout/webhook.js)

Closed payload validation rejects unknown fields, wrong types, duplicate JSON
keys and oversized bodies. Invalid authentication returns 401, origin or scope denial 403,
unknown route or wrong method 404 or 405, exceeded quota 429 and unavailable
authentication or quota services 503. Moderation classification supports a private
review queue. A clear, flagged or unavailable model result all require a human
review before a final disposition. A confirmation GET is treated as a stateful
intent. Browser checkout input supplies a product ID only. Review and transaction
execution remain separately authorized product operations. [Moderation source](https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/_lib/moderation.js) · [Confirmation handler](https://github.com/VJsTV/website/blob/33adaf75d7a64bd35b088840c5765b4d07af1e24/functions/api/subscribe/confirm.js)

Treat statements, confirmation identifiers, order records, consent and moderation
notes as restricted operational data. The [v1 audit summary](audit-summary.v1.schema.json)
contains a status and stable code. Keep request bodies, tokens, identity and contact
data out of model traces and public source. The product owner sets retention and
access rules for private operational records. Review live adapters, field variants,
quota identities and deployed behavior in the authorized product environment.
[#8 API trust and integrity](https://github.com/VJsTV/model/issues/8)

Run `PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_api_policy.py -v`
for the synthetic route matrix, dependency failures and auth binding checks.

An offline host can supply `ApiGate.proof_current` to check a receipt against
its live identity or credential authority. It is checked before downstream
processing and after quota, body validation or moderation. A withdrawn
receipt or unavailable authority yields no admission. The hook confirms
authorization only and cannot execute any queued action.
