# Brand prospects and current campaign intake

The local prospect service ranks organization-level opportunities from admitted
evidence. A public sponsorship record describes an earlier event. It can
contribute to a speculative fit and cannot establish current advertising intent,
a budget, artist consent, or a partnership. A current brief comes from separately
verified inbound intake in a private, authorized campaign scope.

Brand identity is distinct from the owning company, parent companies and a
representative agency. An agency mandate must match the exact brand and campaign
revision, cover the campaign window and pass independent verification. An
unverified mandate, stale response deadline or contradictory latest request is
flagged for review. A new revision supersedes earlier terms. Stable observation
IDs deduplicate imports and collect the admitted sources. A conflicting duplicate
is rejected for review. Suppression on a brand or its corporate lineage removes
that prospect from the output. The host maintains the current opt-out register.

`Prospects.rank` assigns up to 100 deterministic points across objective, format,
territory, audience tags and programming tags, with citations and a next human
review action. `Prospects.campaign` exposes the exact current verified brief only
in the authorized campaign scope. `Prospects.programming` considers the approved
territory and format and returns labelled concepts for a later clearance review.
These scores measure overlap in reviewed facts. They carry no prediction of
reach, conversion or demand. The application performs no personal enrichment,
unsolicited contact or execution.

Use `Prospects.prioritize_organizations` for the manager's prospect queue.
It limits the result to one representative brand per ultimate corporate owner.
The best reviewed fit determines the group's score. Additional subsidiaries
do not accumulate points. A verified inbound brief for the exact objective,
format and territory breaks a score tie. Production companies can own brands
and submit their own briefs. Agencies still need an independently verified
mandate for the specific brand and revision they represent.

Scope and reviewed evidence come from the trusted host. Keep campaign requests,
mandates and budgets in private storage. Use the existing research admission,
agency authorization and brief services at integration boundaries. This contract
adds no production connector or dependency on an unmerged capability.

[Issue #62](https://github.com/VJsTV/model/issues/62) · [Brand prospects schema](../../src/vjstv/schemas/v1/brand-prospect.schema.json)

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_brand_prospects.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

## Pinned agency integration

The research adapter checks public evidence against the current admission
register. The agency adapter verifies the exact partnership context. The intake
adapter checks reviewed location, timezone, dates and declared budget using the
normalized brief and a separate origin verifier. The synthetic replay tests
scope, budget and mandate withdrawal against the owning branches.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
git archive 5156073 src/vjstv/agency/policy.py | tar -x -C "$integration_dir"
git archive 4de3545 src/vjstv/agency/briefs.py | tar -x -C "$integration_dir"
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.agency.brand_intake_replay)
```
