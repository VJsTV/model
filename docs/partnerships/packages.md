# Sponsorship package comparisons

The comparison starts with a reviewed campaign, its budget, one currency and
requested quantities for up to 14 candidate placements. A current reviewed
rate must apply to the exact placement revision. The price and rate validity
come from that card. Unknown amounts and currency gaps require review.

The optimizer compares channel-only, platform-only and combined options. It
searches the candidate set under the budget, current inventory limits and
creative clearance. It maximizes approved placement priority, then contribution,
then prefers the lower price. A tie uses stable placement identifiers. The
comparison reports loss-making placements and excludes packages with negative
contribution.

Internal estimates itemize production, rights, talent, sales commission and
inventory opportunity cost. Prices and costs use integer minor units. Commission
rounds half up once per placement line. Each proposal binds the catalogue
generation, placement revisions, rate revisions, creative clearance receipts
and expiry. Recheck all of these before opening the draft, creating a hold or
recording an independent approval. The hold and recheck are atomic. An emergency
displacement or changed creative requires a new review.

The client-safe draft contains flat fees, labelled placements, timing,
deliverable units and a review remedy for missed units. Historical audience
measurements appear only when independently admitted and cited. Overlapping
measurements are flagged and kept out of any aggregate. Placement counts and
broadcast seconds do not establish impressions, unique reach, conversion or
market demand. The draft does not publish an offer or execute compensation.

[Issue #65](https://github.com/VJsTV/model/issues/65) · [Package schemas](../../src/vjstv/schemas/v1/sponsorship-package.schema.json) · [Inventory ledger](inventory.md)

## Offline replay

```sh
make check PYTHON=python3.12
make demo PYTHON=python3.12
make check-schemas
PYTHONPATH=src:tests python3.12 -m evals.agency.sponsorship_replay
PYTHONPATH=src:tests .venv/bin/python -m evals.agency.sponsorship_schema_replay
```

The versioned replay uses wholly synthetic rate and cost assumptions. All three
formats produced proposals for the sample budget. Raising the synthetic
production costs excluded all loss-making proposals. No audience figures were
supplied for the sample new brand.

The integration replay uses the owned brand clearance and commercial scenario
engine. The commercial call reconciles one already-quoted package and does not
estimate demand. Both calculations returned 2,900 EUR minor units of
contribution on the combined fixture. The hold contained two placements, and an
artist veto then blocked the held draft.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
git archive 92f968f src/vjstv/partnerships/brands.py src/vjstv/partnerships/brand_adapters.py \
  src/vjstv/partnerships/clearance.py tests/test_brand_prospects.py tests/test_brand_clearance.py |
  tar -x -C "$integration_dir"
git archive a2e4845 src/vjstv/commercial | tar -x -C "$integration_dir"
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.agency.sponsorship_integration)
```

[Brand clearance PR](https://github.com/VJsTV/model/pull/131) · [Commercial scenario engine PR](https://github.com/VJsTV/model/pull/120)
