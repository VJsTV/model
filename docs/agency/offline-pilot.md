# Single-project offline agency pilot

Run from a clean checkout of the pilot branch with Python 3.12. The rehearsal
uses the checkout's domain code and test fixtures. It checks for attempted
network or subprocess operations, and opens and cleans up a private temporary
SQLite workflow ledger.

```sh
PYTHONPATH=src:tests python3.12 -m examples.agency.pilot
PYTHONPATH=src:tests python3.12 -m examples.agency.pilot --variant partial_broadcast --view sponsor
PYTHONPATH=src:tests .venv/bin/python -m evals.agency.operational_schema_replay
```

The `--view` selector produces separate artist, manager, client and sponsor
outputs from the synthetic rehearsal. The default `all` output is an internal
audit trace. Actual recipient access requires grants in each owning service.

A manager represents the opted-in mapping artist through a scoped mandate.
The reviewed watchlist produces a current opportunity. The client brief for
that opportunity binds the project journal, two verified roles, shared
projector and EUR 4,500 budget. The calendar confirms two feasible teams.
The selected team has a recorded tentative hold, which the simulation
releases before independently rechecking availability and preparing the
human-reviewed proposal. The versioned brief, shortlist and proposal digest
remain in the project trace. The roster projects direct credited work and
verified technical capabilities under the current mandate.

The brand partnership is assessed before simulated production. The cleared
excerpt is tied to the same project and artist, and the channel opening and
site card carry their respective sponsorship disclosures. A distinct reviewer
approves exact inventory and creative revisions. The project journal records
artist and client reviews, four accepted milestones, a EUR 4,000 client
estimate, EUR 1,800 artist net compensation across the team and EUR 1,800
project contribution. The separate EUR 90 sponsorship package estimates
EUR 29 in contribution. The figures come from synthetic fees and costs.

An acknowledged schedule establishes application. Independent timed
observations establish 30 playable seconds against 25 promised seconds.
A separate site observer verifies one render. The partial playback variant
observes 15 playable seconds and marks the channel obligation missed.
Audience reach and impressions remain unknown. The output pairs a
recipient-safe report with the offer or accepted project, and retains
separately scoped manager, matching, talent and sponsor review evidence.
The curator sees a three-channel editorial proposal and a manual comparison.
Programme eligibility checks themes, rights, duration, captions, warnings and
declared technical compatibility. An interrupted programme has a cited
replacement for human review, and labelled sponsor inventory stays separate.
The engineer sees a pinned, read-only source excerpt in a separate task.

The coordinator reopens SQLite after an interrupted staffing read and resumes
within the original call budget. Staffing depends on a reviewed discovery
proposal. Package drafting depends on a reviewed advertiser card. Both
handoffs pin the exact approval and proposal digest. The trace also shows a
cancelled task and one that exhausts its budget.

| Variant | Expected result |
| --- | --- |
| Changed date | Journal advances its brief revision and rejects the old approval |
| Revoked consent | Approved package loses eligibility and the artist still has a separately authorized opportunity |
| Unavailable model | The configured local route pauses before holding availability or preparing a proposal |
| Contradictory budget | Brief requires clarification before scheduling or approving a price |
| Partial broadcast | Channel obligation is missed and the site render remains independently verified |

The report holds actual simulation review receipts, proposal IDs and cited
observations. The versioned expectations enforce the baseline and failure
branches, minor-unit totals, current authorization and outward report
content. This replay contains no audiovisual media or model weights.
[Input fixture](../../examples/agency/pilot-input.v1.json) · [Expected output](../../examples/agency/pilot-expected.v1.json)

## Acceptance audit

| Issue | Verified | Remaining |
| --- | --- | --- |
| [#12](https://github.com/VJsTV/model/issues/12), [#14](https://github.com/VJsTV/model/issues/14), [#17](https://github.com/VJsTV/model/issues/17) | The pilot handles local inference unavailability and uses the existing read-only engineering broker. The repository has separate engineering diagnostic and fixture-repair tests. | Native inference qualification and production engineering authorization. |
| [#55](https://github.com/VJsTV/model/issues/55) to [#61](https://github.com/VJsTV/model/issues/61) | Authorized roster and project lead, feasible alternatives, calendar hold, dated brief revisions, independent proposal approvals, accepted milestones and scoped compensation estimates. | Live research feeds, creator mandates and project intake. |
| [#42](https://github.com/VJsTV/model/issues/42), [#62](https://github.com/VJsTV/model/issues/62) to [#65](https://github.com/VJsTV/model/issues/65) | Verified fixture intent, independent creative clearance, labelled cross-platform inventory, cost comparison and approved simulation receipts. | Live rates, real agreements, production inventory and approval authorities. |
| [#66](https://github.com/VJsTV/model/issues/66) | Recipient-scoped reports distinguish scheduled obligations, independent playback, page renders, impressions and unique reach. Frozen playback and artist withdrawal are replayed. | Independently verified live playback and audience sources. |
| [#67](https://github.com/VJsTV/model/issues/67) | Rights-aware three-channel recommendations, manual comparison, replacement after a cancelled premiere, technical eligibility and paid-placement separation. | Production delivery capabilities and owner review. |
| [#68](https://github.com/VJsTV/model/issues/68) | Typed owner-scoped tasks, reviewed handoffs, retry after reopen, cancellation, execution budgets and independent approvals. | Provisioned production identities and local runtime qualification. |
| [#69](https://github.com/VJsTV/model/issues/69) and [#70](https://github.com/VJsTV/model/issues/70) | Existing outcome and independent holdout work remains separate. The pilot has frozen synthetic scenario expectations and deterministic replay. | Approved training data, native comparison, and independent promotion decisions. |
| [#71](https://github.com/VJsTV/model/issues/71) | Six scenarios, four recipient projections, versioned schema and a direct repository command with no external action attempts. | Independent review and merge. |

## Promotion and recovery

The replay is eligible for independent review as a synthetic integration.
A release still requires an admitted local model and license, an independent
reviewer, current evidence and policy pins, and a rollback receipt for the
affected capability. A review sign-off cannot transfer between model,
policy or brief revisions. If a rights, privacy or delivery gate fails,
disable the affected capability, restore the last independently approved
bundle if available, reapply current vetoes and withdrawals, and rerun
qualification before restoring access. No qualified production rollback
target was available for this pilot. [Release gate #43](https://github.com/VJsTV/model/issues/43) · [Programme epic #52](https://github.com/VJsTV/model/issues/52)

[Wire schema](../../src/vjstv/schemas/v1/offline-agency-pilot.schema.json)
