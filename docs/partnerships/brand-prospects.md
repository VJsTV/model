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
