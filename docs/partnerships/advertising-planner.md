# Offline advertising planner

`plan_campaign` accepts a scoped, verified campaign and the exact candidate
placements and creative digests. It returns cited programming concepts, a
private comparison of eligible package options, and each separately authorized
client draft. Costs use approved rates in integer minor units. The manager view
shows the reviewed budget, selected cap, versioned rate inputs, production,
rights, talent compensation, commission, inventory opportunity cost and
contribution. The client view shows labelled deliverables, flat fees,
evidence and the review remedy for missed units.

The package engine compares channel-only, platform-only and combined options
against the same reviewed brief. A manager can take the exact proposal digest
to independent commercial review. Edited creative, new prices or changed
inventory require a fresh validation. The planner uses read-only services.
Historical audience observations retain their metric and period, with no
aggregate across possibly overlapping audiences. Withdrawn evidence and
measurements for the wrong surface are omitted.

## Replay

```sh
PYTHONPATH=src:tests python3.12 -m evals.agency.sponsorship_integration --plan
PYTHONPATH=src:tests python3.12 -m evals.agency.sponsorship_integration
PYTHONPATH=src:tests .venv/bin/python -m evals.agency.sponsorship_schema_replay
```

The example is a synthetic French festival campaign with separately reviewed
channel underwriting and promoted site events. At a planning cap of 9,000 EUR
minor units, the combined draft costs 8,500 minor units and estimates 2,450 in
contribution. The same approved event creative cannot fill a paid project card.
There are no verified audience measurements in the example. The second command
exercises a separate synthetic hold and confirms it cannot keep a draft eligible
after artist withdrawal.

## Acceptance audit

| Issue | Verified locally | Remaining qualification |
| --- | --- | --- |
| [#42](https://github.com/VJsTV/model/issues/42) | Exact production, rights, talent and commission costs reconcile to the commercial engine. Existing feasibility tests cover sale and refund conservation, chargebacks, cross-currency gaps and unknown market inputs. | Owner-reviewed demand, rates, cost inputs and a voluntary pilot. |
| [#55](https://github.com/VJsTV/model/issues/55) | Existing scoped agency intake replay verifies principal, tenant, project and subject. The planner requires both comparison and client-draft authorization. | Production partner identities and reviewed private grants. |
| [#62](https://github.com/VJsTV/model/issues/62) | Reviewed public history, organization lineage, the prospect queue, agency mandates, intake freshness and multi-format campaigns. Evidence withdrawal and suppression remove affected records. | Authorized organization research and verifiable inbound sources. |
| [#63](https://github.com/VJsTV/model/issues/63) | Exact format, venue, surface, rights, editorial review, disclosure and competing-sponsor rules. Existing and new tests cover mismatched creative, sibling conflicts and withdrawn consent. | Real agreements, venue restrictions and creative approvals. |
| [#64](https://github.com/VJsTV/model/issues/64) | Atomic synthetic holds and rollback, capacity conflicts and emergency displacement. A new category exclusion displaces the entire affected bundle. | Authorized inventory inputs and operational qualification. |
| [#65](https://github.com/VJsTV/model/issues/65) | All three package options, rate validity, unknown amounts, negative margins, unavailable placements, overlapping audience records and a separate client draft. | Reviewed rate cards and independent human review before external use. |
| [#66](https://github.com/VJsTV/model/issues/66) | Existing synthetic delivery reconciliation tests cover independent channel playback and labelled site observations. The planner makes draft commitments reviewable and does not infer delivery. | Production playback observations, site measurements and independent attribution. |
| [#70](https://github.com/VJsTV/model/issues/70) and [#71](https://github.com/VJsTV/model/issues/71) | The independent pinned holdout and safety tests replay synthetic cases. The new planner integration covers the sponsor slice. | Complete pilot qualification with authorized data, approved model weights and independently verified outcomes. |

[Manager plan schema](../../src/vjstv/schemas/v1/advertising-plan.schema.json) · [Package contracts](packages.md) · [Programme epic #52](https://github.com/VJsTV/model/issues/52)
