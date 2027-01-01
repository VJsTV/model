# Agency workflow acceptance audit

Baseline `b75f5ab` on `main`. Results come from synthetic fixtures and the
repository's existing test suites.

| Issue | Status and verified behavior | Remaining work |
| --- | --- | --- |
| [#55](https://github.com/VJsTV/model/issues/55) | Implemented on the baseline. Agency authorization and scoped field tests cover unauthorized tenant and project access, revocation and expired authority. The workflow reuses action-scoped consent and delegation for discovery, matching and proposal review. | Agency production principals, owner permissions and data provisioning require separate qualification. |
| [#56](https://github.com/VJsTV/model/issues/56) | Implemented on the baseline. Brief tests cover festival projection, remote broadcast and branded installation inputs, conflicting dates, ambiguous currencies and missing rights. The workflow adds a French fixture with source spans, an application question and date-change invalidation. | Intake depends on reviewed, structured source statements. Unstructured model extraction has no qualified evaluation. |
| [#57](https://github.com/VJsTV/model/issues/57) | The reviewed implementation lived outside the baseline. The discovery branch brings it onto current main and tests deduplication, separate editions, stale and cancelled calls, reopening, revocation and cited filters. | No authorized real feeds were configured for this work. The workflow uses captured synthetic pages. |
| [#58](https://github.com/VJsTV/model/issues/58) | Implemented on the baseline. Roster tests cover direct attribution without transferring studio credits, scoped mandates, unknown availability and profile withdrawal. The workflow consumes reviewed portfolios for all three synthetic artists. | Real creator records, evidence and mandates require separate provisioning. |
| [#59](https://github.com/VJsTV/model/issues/59) | Implemented on the baseline. Calendar tests cover local-time folds, travel, atomic resource holds and retries. The workflow tests a touring conflict. The staffing adapter now requires a calendar demand for each equipment unit. | The workflow reads availability during shortlisting. Reservation and confirmation remain local simulations covered by calendar tests. |
| [#60](https://github.com/VJsTV/model/issues/60) | Implemented with deterministic rules and lexical ranking on the baseline. The workflow checks both directions, verifies shared resources and returns unfilled roles when appropriate. The evaluation branch shows missed recommendations and team compatibility against frozen judgments. | Frozen vectors only for the semantic comparison. Native models and learned reranking remain unqualified. |
| [#61](https://github.com/VJsTV/model/issues/61) | Implemented on the baseline. The workflow exercises the client-safe draft, independent approvals, revised dates and partial settlement. Existing tests also cover unknown fees, currency separation, negative contribution and idempotent acceptance. | Estimates and simulated approvals remain local. External offers, bookings and settlements require separately authorized integrations. |
| [#68](https://github.com/VJsTV/model/issues/68) | The typed agent tests and pinned rehearsal cover review routing and unauthorized operations. This manager rehearsal drives the underlying services directly. | A unified, qualified runtime with approved real sources and model weights remains open. |
| [#70](https://github.com/VJsTV/model/issues/70) | The independent pinned holdout and safety tests replay offline. The matching report adds per-direction miss counts, cold-start coverage and verified team outcomes. | The holdout result is synthetic. Model promotion needs approved weights and independent qualification. |
| [#71](https://github.com/VJsTV/model/issues/71) | This rehearsal covers the artist and client path from opportunity discovery through partial delivery and settlement estimates. | The full sponsor and broadcast pilot remains separate from this manager slice. |

Run the manager rehearsal from the repository root.

```sh
PYTHONPATH=src python3.12 -m evals.agency.project_workflow_replay
```

[Manager report fields](project-proposals.md) · [Opportunity source contracts](opportunity-watchlist.md) · [Matching evaluation](team-matching.md) · [Programme epic #52](https://github.com/VJsTV/model/issues/52)
