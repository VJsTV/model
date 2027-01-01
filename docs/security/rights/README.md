# Shared rights and consent policy

Use `RightsEngine.decide` at an operation boundary. The owner supplies a current
rights snapshot and an independently stored `PolicyHead` with its generation and
fingerprint. A failed or missing authority read returns `REVIEW`; a stale or
restored snapshot returns `DENY`. The owner advances the checkpoint when a
contract, consent, rendition profile or evidence revision changes. Keep this
checkpoint outside restored cache and application snapshots. The prior flat
`Grant` and `evaluate` remain available to existing callers.

## Required scope

A [v1 rights request](../../../src/vjstv/schemas/v1/rights-use.schema.json) binds a licensee, edition, rendition and
rendition revision to an exact route, action, purpose, territory and agreement
bundle revision. The bundle contains current agreement terms with their individual
revision IDs. Use a distinct purpose when the approved campaign or processing
purpose changes. A territory rule may explicitly name `*`; the requested territory
must identify a single territory. Agreement validity uses half-open UTC intervals.

A rendition profile accounts for creator, performer, recording, visual and music
layers. List each applicable rightsholder and identify absent layers through
admitted profile evidence. Multiple holders in a layer each require approval.
Permission scopes distinguish use in an embed, broadcast, paid campaign, edit,
analysis, license, download, transcription, publication and redistribution.
Shared training requests always return `training_disabled`.

| Decision | Applicable rule |
| --- | --- |
| `ALLOW` | Every holder has an in-scope, in-territory and current reviewed permission backed by admitted evidence |
| `DENY` | An explicit conflicting restriction, withdrawal, expired license, missing scoped permission, stale policy or disabled capability blocks use |
| `REVIEW` | A disputed claim, conflicting agreement revisions, unknown rendition or unavailable evidence needs independent review before use |

Use the [v1 decision](decision.v1.schema.json) for reason codes, a short explanation, per-holder findings,
source ID and revision citations, and a time-bounded dependency. Evidence admission
is checked for the exact request. Citations contain admitted opaque IDs and
revisions. Store the full evidence locators, credit terms, records of ownership,
consent, and any personal information in the authorized private register. Rights,
factual review and test outcomes have separate controls.

## Disputes, withdrawal and dependencies

Maintain a sequence-ordered consent history per rightsholder. Withdrawal blocks
that holder's uses; a dispute requires review. Clear a hold only with independent
review and admitted evidence pointing to the exact active event. Reinstatement
also requires a matching replacement agreement and an effective date at or after
reinstate approval. The rights engine reapplies the current restrictions on every
read. Use an owner-controlled consent register for source and reviewer authenticity.

Record approved output dependencies with `RightsDependencies.remember`. Before
serving cached search results, derived clips, campaign drafts or engineering memory,
check the original use with `can_serve` and the current authority. `invalidate`
returns blocked IDs for the owning index or cache to purge. The first implementation
invalidates dependencies conservatively when the snapshot fingerprint changes.
Connect each product, gateway, media or release caller to the live authority for
its own scope before using this policy outside fixtures.

Issue #55 owns actor delegation, tenant isolation, client context and approval
queues. This module answers whether a specific asset use is cleared in a given
scope. [Shared rights issue](https://github.com/VJsTV/model/issues/7) · [Agency policy boundary](https://github.com/VJsTV/model/issues/55)

Replay the synthetic decision cases with Python 3.12.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_rights_policy.py -v
make check
make demo
```

Rights decisions recheck the evidence they used and the independent policy
head before returning. If evidence changes as the engine evaluates another
layer, a previously allowable use requires review. An explicit denial
remains binding and withdrawn citations are withheld. A stored
authorization must still pass the live revalidation boundary.
