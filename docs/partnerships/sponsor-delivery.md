# Sponsor delivery reconciliation

A scope-authorized report joins an approved obligation, campaign revision, outlet,
territory, placement, schedule or website revision, expected creative digest
and delivery window. The package adapter accepts independently reviewed
inventory approvals. An applied scheduler receipt records application only.
Channel delivery additionally requires an independent timed observation and
creative verification for the accepted attempt. Website delivery requires an
independent render of the exact labelled placement.

The reconciler admits current rights and evidence before awarding any units.
It deduplicates replayed receipts, unions intersecting broadcast intervals and
clips observations to the approved window. Frozen, unplayable and wrong-creative
intervals provide negative evidence when the exact target is verified. Late,
unauthorized and stale-revision records earn zero credit. Conflicting
observations are disputed. Unobserved coverage and missing authority stay
unknown. A shortfall is confirmed only when the independently known failures
make the promised target impossible. Measured playback can exceed the
contracted target. Credits are capped at the obligation.

The report exposes verified playable advertising seconds, website renders
and measured viewable impressions as distinct units. The viewability count
includes only verified measured renders and exposes its denominator. Unique
audience is available only from a separately admitted measured aggregate for
the exact outlet, creative and window. Reports never sum audiences across
outlets or infer unique viewers from playback, renders or impressions.
Website units are confirmed missed only with an independently verified
complete placement log covering the cleared window. Its manifest must match
the admitted render receipt IDs. A partial export or a contradictory manifest
keeps the affected coverage unknown.

## Reviewed remedies

A confirmed shortfall can support a replacement placement with current
inventory and clearance evidence, or a credit estimate using explicitly
reviewed per-unit terms, currency and maximum amount. A separate reviewer
checks the exact report and proposal digests. A report replay produces the
same review identifier. The service returns review drafts and has no publishing,
rescheduling, payment or credit issuance operation.

[Issue #66](https://github.com/VJsTV/model/issues/66) · [Delivery report and observation schema](../../src/vjstv/schemas/v1/sponsor-delivery.schema.json)

## Offline replay

```sh
make check PYTHON=python3.12
make demo PYTHON=python3.12
make check-schemas
PYTHONPATH=src:tests python3.12 -m evals.broadcast.sponsor_delivery_replay
```

The synthetic overlap, freeze, missing coverage and contradiction fixtures verify
timed accounting. The sponsor report replay also covers website rendering and
reviewed credit. To exercise the owning placement, scheduler and QoS contracts
while their branches are under review:

```sh
replay_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$replay_dir"
git archive ec2ed5e src/vjstv/partnerships/inventory.py src/vjstv/partnerships/packages.py \
  tests/test_sponsor_inventory.py tests/test_sponsor_packages.py tests/fixtures/partnerships/inventory.v1.json \
  tests/fixtures/partnerships/package-pricing.v1.json | tar -x -C "$replay_dir"
git archive 47b64cd src/vjstv/broadcast.py src/vjstv/broadcast_qos.py | tar -x -C "$replay_dir"
(cd "$replay_dir" && PYTHONPATH=src:tests python3.12 -m evals.broadcast.sponsor_delivery_integration)
```

[Inventory PR](https://github.com/VJsTV/model/pull/132) · [Package PR](https://github.com/VJsTV/model/pull/133) · [Scheduler receipt PR](https://github.com/VJsTV/model/pull/110) · [Independent QoS PR](https://github.com/VJsTV/model/pull/113)
