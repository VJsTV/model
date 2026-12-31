# Commercial scenario engine

Use `vjstv.commercial.scenario.Scenario.parse`, `evaluate`, `compare` and
`sensitivity` from the local Python host. The engine covers booking and
representation, commissioned audiovisual work, sponsored broadcasts, brand
and festival partnerships, promoted projects and events, digital asset
licensing, subscriptions, corporate production, and education or
professional services. Each scenario binds an offer type, sales unit,
currency, valuation date and half-open planning period. Supply compatible
period-specific direct costs from the relevant reviewed producer or cost
scenario as dated assumptions. [Issue #42](https://github.com/VJsTV/model/issues/42) · [Cost model #95](https://github.com/VJsTV/model/pull/95) · [Broadcast provider scenarios #114](https://github.com/VJsTV/model/pull/114)

## Accounting conventions

- Every money input is an integer in the named currency's minor unit.
  Rates use integer basis points. Calculate fractional money per order
  with half-up rounding, then multiply by the projected whole order
  count. Projected orders are the floor of eligible opportunities
  multiplied by conversion. The model uses a common price and unit
  economics within each scenario.
- A projected sale initially collects the full unit price. Delivery
  shortfalls return the unearned share. A cancelled scenario uses a
  separate explicitly modeled retained-fee assumption. Apply other
  refunds to the remaining billable amount and chargebacks to the
  post-refund balance. The processing fee applies to the original
  charge. The dispute fee is an expected per-order reserve while a
  balance remains exposed. Use the paired reconciliation rehearsal for
  actual event ordering and rounding.
- Agency revenue is the commission on retained receipts. The remainder
  is creator pass-through. Principal revenue is net customer receipts,
  with creator compensation included in direct costs. Additional
  guarantees and fees paid by the agency belong in direct creator
  compensation. Creator outcomes include both pass-through and direct
  compensation.
- Creator, rights, production and support costs each support fixed
  outlays, per-order cost, a full-delivery cost prorated by the work
  incurred, and a share of retained customer receipts. Work incurred and
  billable delivery are independent. This preserves sunk expenditure in
  cancelled and partial cases. Contribution deducts all direct costs
  including payment fees. Common overhead, sales tax, withholding,
  cross-currency conversions, and statutory revenue recognition require
  separate review.
- Break-even orders are the fixed costs divided by positive per-order
  contribution, rounded up. Break-even opportunities use the same
  conversion and whole-order rules. Zero conversion, unknown inputs,
  and nonpositive unit contribution have explicit states. Comparisons
  require the same currency, dates and period. Break-even order deltas
  are provided when sales units match. Sensitivity replaces one
  input per trial.
- Source records retain their kind, opaque evidence reference,
  revision, and effective date. Missing or later-dated inputs remain
  null wherever they affect a result. A known zero quantity makes its
  dependent cost zero. Rights revocation, unconfirmed rights, sponsor
  conflicts, unknowns, losses and cancellation are explicit review
  blockers. Every result remains an offline review calculation.

Keep private assumptions and contracts in the approved local environment.
Downstream projects and agency workflows may consume a dated, scoped report.
The engine creates no offer, booking, payment, campaign, or delivery action.
[Agency policy #115](https://github.com/VJsTV/model/pull/115) · [Project settlement handoff #61](https://github.com/VJsTV/model/issues/61) · [Sponsor proposal handoff #65](https://github.com/VJsTV/model/issues/65)

## Reproduce

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_commercial_scenario.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[Scenario schema](../../../src/vjstv/schemas/v1/commercial-scenario.schema.json) · [Result schema](../../../src/vjstv/schemas/v1/commercial-scenario-report.schema.json) · [Synthetic test vector](../../../tests/fixtures/commercial/unit-economics.v1.json)
