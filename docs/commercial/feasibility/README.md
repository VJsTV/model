# Commercial feasibility rehearsal

Nine offers are compared under low, central, high and unresolved-market
conditions. All numeric assumptions are synthetic, in EUR minor units,
valued on 2026-12-30 for the January 2027 planning period. Independent
price, demand, conversion, creator economics, licensing quotes and support
costs still require owner-approved evidence for commercial decisions.
Every offer's unresolved-market scenario leaves price, demand, conversion
and contribution blank. [Scenario conventions](scenario-engine.md) · [Issue #42](https://github.com/VJsTV/model/issues/42)

The public website compare showed a checkout webhook change since the
issue's source pin. The pinned inventory documents that checkout and
fulfillment belong to the independently controlled product. This rehearsal
uses no product API, payment account, private commercial record or Drive
material. [Product source inventory](../../evidence/product/inventory.md) · [Website revision comparison](https://github.com/VJsTV/website/compare/4c35d1ebb9d99fb776a5f238536c5a33202029f2...33adaf75d7a64bd35b088840c5765b4d07af1e24)

## Illustrative contribution in EUR

| Offer | Low | Central | High |
| --- | ---: | ---: | ---: |
| Artist booking and representation | 66.70 | 445.80 | 1,176.60 |
| Commissioned audiovisual projects | -17.00 | 113.50 | 420.90 |
| Sponsored broadcast programming | -260.00 | 83.40 | 696.10 |
| Brand and festival partnerships | -210.00 | 619.40 | 1,691.10 |
| Promoted projects and events | -81.88 | 43.50 | 251.60 |
| Licensed digital assets | -138.27 | -9.48 | 227.40 |
| Premium access and subscriptions | -281.36 | 22.24 | 369.00 |
| Corporate event productions | -1,350.00 | -744.90 | 1,618.50 |
| Education and professional services | -671.50 | 736.00 | 2,222.00 |

The completed audiovisual commission illustrates €113.50 contribution.
The completed corporate event case loses €744.90. A cancelled sponsorship
loses €456.60 with retained fees and sunk costs. A partially delivered
festival partnership loses €450.30 after delivery adjustments, other
refunds, chargebacks and work already incurred. Separate cases block
a revoked digital license and an open sponsor conflict. The sensitivity
sweeps vary artist commission, broadcast production cost and digital
conversion, holding other dated assumptions constant.

## Sale and refund rehearsal

The €100 synthetic sale is paid and fulfilled symbolically in the existing
callback simulator. A repeated paid callback is idempotent and a full refund
withdraws the entitlement. The reconciliation ledger records the capture,
fee, payout, refund, and clearing reimbursement separately. Each observation
moves exact minor units between named accounts. The customer's net balance
and provider clearing finish at zero. The processor retains €2.30 and the
platform incurs the matching €2.30 loss. Creator settlement is zero in this
particular fixture because the net sales base is zero and there is no
guarantee. The event identity, chronology, currency and scenario must match.
Cross-currency events require their own ledger and an approved conversion
policy outside this rehearsal. Balances, variances, and unsettled clearing
are reported separately. [Callback simulator #82](https://github.com/VJsTV/model/pull/82) · [Cash event schema](../../../src/vjstv/schemas/v1/commercial-cash-event.schema.json) · [Reconciliation schema](../../../src/vjstv/schemas/v1/commercial-reconciliation.schema.json)

## Decision handoff

Revenue and cost sensitivities support a reversible, voluntary offline
exercise with a capacity-limited set of authorized test cases. Any real
pilot requires the owner's rights and conflict review, explicit creator
participation, independent price and demand evidence, and a reviewed
maximum downside and support budget. Keep curation, publication and stream
control with their owners. Use all eligible opportunities as the
conversion denominator and all fulfilled units as the support and cost
denominator. Report withdrawn and cancelled units separately. Stop for
unresolved rights, sponsor conflict, unexplained ledger differences, a
budget breach, or missing evidence needed to establish contribution.
This report supplies no launch decision.

## Verification

```sh
PYTHONPATH=src python3.12 evals/commercial/feasibility.py
PYTHONPATH=src python3.12 -m unittest discover -s tests -p 'test_commercial*.py' -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

The optional callback replay was tested with the pinned simulator branch
`c1b6942`, whose files are kept outside the production package for this
work. With that ref present locally, run the integration test in a disposable
overlay.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
git archive c1b6942 src/vjstv/commerce_simulation.py tests/test_commerce_simulation.py |
  tar -x -C "$integration_dir"
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.commercial.commerce_replay)
```

[Versioned feasibility fixture](../../../evals/commercial/feasibility.v1.json)
