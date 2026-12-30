# Synthetic payment reconciliation

`CommerceLedger` models owner-priced orders, provider callbacks and a local
symbolic entitlement outbox for an approved product and license revision. It
requires the [API admission policy](route-trust.md) and a trusted adapter that
verifies raw bytes, provider identity and timestamp. The adapter runs on every
[versioned callback](payment-callback.v1.schema.json), including a retry.
The offline executor records local facts and opaque entitlement IDs only.

## Reconcile callbacks and fulfill once

1. Register a server-priced order with opaque buyer, provider and product IDs,
   exact amount in minor units, currency, license revision and a fixed expiration
   for symbolic access. Reusing an order ID with different terms conflicts.
   Browser checkout accepts a product ID. A trusted catalogue supplies prices.
2. Authenticate the provider callback and validate its shape before reading the
   ledger. Reconcile provider principal, order, product, amount, currency and
   license revision. The simulation treats refunds as reversals of the exact full
   order amount.
3. Uniqueness is scoped to provider and event ID. A valid retry with equivalent
   verified fields acknowledges the original event. Changed terms under the same
   ID conflict. A late payment leaves a refunded or disputed order in its blocked
   state. Event receipt, order transition and outbox write share one SQLite
   transaction.
4. A paid order creates one outbox item. A local consumer checks current payment
   authority and licensing before creating a single symbolic entitlement. A replay
   returns the same ID and fixed expiry. Refund or dispute cancels the outbox and
   suppresses access, including prior fulfillment. Independent owner review
   handles resolution of disputed orders.

| Current state | Valid payment | Valid full refund | Valid dispute |
| --- | --- | --- | --- |
| Pending | Paid and queue one item | Refunded | Held |
| Paid | Keep existing item | Refunded and cancel | Held and cancel |
| Held | Keep held | Refunded | Keep held |
| Refunded | Keep refunded | Keep refunded | Keep refunded |

## Current rights and recovery

The owner supplies `payment_current` and `license_current` checks over trusted,
current snapshots. Fulfillment and authenticated buyer reads both require literal
approval from each check. Bind `license_current` to the exact approved media
license and its rendition, actor, purpose, territory, and agreement revision using
the shared layered rights engine. The callbacks are local policy reads. Keep their
provider credentials, contract details and buyer identities in the approved private
host boundary. An old SQLite copy can record a previously paid state, so restores
use the independent current provider and rights checkpoints before serving access.
[Shared rights implementation](https://github.com/VJsTV/model/pull/80)

The fixture ledger simulates delivery through an immutable symbolic entitlement.
Keep the rehearsal IDs and event data synthetic. Separate provider reconciliation,
review of commercial licensing, and any production delivery or notification.
Production integration requires owner approval for provider authentication,
transaction recovery and controlled delivery. [API integrity issue](https://github.com/VJsTV/model/issues/8) · [Licensed pack issue](https://github.com/VJsTV/model/issues/39)

Replay the synthetic cases with Python 3.12.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_commerce_simulation.py -v
make check
make demo
```
