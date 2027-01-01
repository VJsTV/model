# Sponsored creative clearance

A paid concept enters this review only with a current verified campaign. The
creative binds the brand and campaign revisions, exact programme and rendition,
asset, logo and copy digests, music manifest, artists, likeness use, channel,
territory, venue, time window and sponsorship disclosure. Its digest is the
purpose identifier for the shared layered rights engine. Changed media, copy,
disclosure, brand, territory or replay dates require a new review.

Underwriting, paid placement, endorsement, edited excerpts and replay carry
distinct uses. An edited replay needs editing rights in addition to the applied
placement rights. Commercial campaign authorization is required for every
sponsored use. Broadcast and platform uses also need their own channel rights.
The declared music manifest must agree with the shared rights findings. The
asset reviewer verifies the manifest against the exact rendition.

The verified brief can explicitly authorize additional formats alongside its
primary format. Normalized intake requires the full reviewed format list.
Each creative still needs independent rights, disclosures and approvals for
its selected format and exact surface. Venue partnerships need venue review.
Promoted events match event promotion placements. Festival partnerships can
match festival coverage or event promotion inventory.

The trust host supplies current, independently verified rights and editorial
reviewers, asset and inventory reviewers, required brand approvers and any venue
reviewer. An artist must approve the exact association. If the creative uses
their likeness, a separate scoped likeness decision is required. A sponsor
exclusivity conflict blocks the draft, including a conflicting sibling brand
under the same owner. Adjacency and venue restrictions remain scoped to the
placement. A disclosure needs the proposed brand and surface. The label
`funded_by` is reserved for underwriting.

The local draft register keeps review links for proposals and staged items. Reads
recheck the independent clearance checkpoint, shared rights checkpoint, current
campaign, evidence and approvals. A veto or withdrawal blocks the links at once.
The invalidation operation can remove the affected local links. A backup can
restore a link only when its saved receipt is identical to the current clearance.
The authority head must come from the live owner-controlled register, separately
from a restored snapshot. The fallback asks a human to review an unbranded
alternative and omits the private reason. It does not clear an alternative.

An allowed decision qualifies a draft for human review and expires with the
campaign response deadline or proposed usage window, whichever is earlier. The
client-safe draft includes the labelled use, programme, objective, time window
and cited public programme and brand evidence. Operational release requires
its own owner approval and current policies. This module does not reserve
inventory or publish placements.

[Issue #63](https://github.com/VJsTV/model/issues/63) · [Creative and draft schemas](../../src/vjstv/schemas/v1/brand-clearance.schema.json)

## Offline replay

```sh
make check PYTHON=python3.12
make demo PYTHON=python3.12
make check-schemas
PYTHONPATH=src:tests python3.12 -m evals.agency.brand_clearance_replay
PYTHONPATH=src:tests .venv/bin/python -m evals.agency.brand_schema_replay
```

The versioned synthetic replay includes two ranked organization prospects, one
programme concept, one cleared draft case and four blocked or review cases.
It exercises the shared rights engine in the tests. The veto case invalidates
both a proposal and a staged item. No learned ranking or release qualification
was executed. See the [prospect intake replay](brand-prospects.md) for the pinned
integration with agency policy and normalized briefs.
