# Project drafts, production plans and settlement estimates

Use the [private journal](project-journal.md) to track the lead, plan, approvals
and fulfillment. The host supplies authenticated principals, current evidence
admission, and a private proposal lookup keyed by tenant, project and digest.
Store proposal terms in the authorized private project system. Keep private
briefs, bids, compensation and journal files outside Git.

## Draft and review

- Use `qualified_brief` to admit the pinned normalized brief. Use
  `shortlist_artifact` to check a complete eligible team through the matching
  engine. Use `availability_artifact` for a read-only calendar probe covering the
  exact people and mapped production windows. Store reviewed evidence for both
  artifacts and limit the validity of the calendar check.
- `ProjectProposals.record_draft` binds a private estimate to the current
  project, brief, shortlist, calendar plan and outstanding milestones. Record
  the required reviews against the proposal digest. Use
  `ProjectProposals.start_production` for the local production review. It checks
  pricing and re-runs the sources before the journal checks the human decisions.
  The project state makes no calendar reservation or booking.
- The manager can read private currency totals, artist-by-artist compensation
  and a technical checklist with responsibilities, deadlines and due reminders.
  The assigned client receives a separate draft after the independent reviewer
  approves. Its fields are limited to controlled deliverable labels, dates,
  the offered total in each currency and a separately admitted client-facing
  citation. Another tenant, an expired calendar check, missing price assumptions,
  a withdrawn approval or negative contribution blocks the relevant draft.
- The shared agency adapter checks current policy and per-subject grants.
  The host owns the authoritative revision, subject and role bindings. Recheck
  them and the underlying evidence on restore. Use the same current authority
  for the matcher and calendar adapters.

## Estimates and reconciliation

Each deliverable uses explicit fees in integer minor units with a valuation
date. Net artist pay is gross compensation minus commission. Commission is
rounded half up per artist line. Contribution subtracts net artist pay, crew,
travel, usage and contingency from the estimated client charge. There is no
cross-currency total or implied conversion. Null input remains unknown. The
commercial engine adapter evaluates the same approved assumptions per currency.

Partial delivery means the client accepted some of the agreed deliverables.
Break work into separately priced milestones when it needs separate acceptance.
Settlement uses each accepted milestone's original production-approved terms.
An additive cancellation amount for remaining work comes from the most recent
production-approved proposal. A later unapproved draft cannot supply that
amount. Unknown cancellation terms and negative amounts requiring review are
identified in the estimate. The reconciliation receipt pins the estimated
report digest. It does not create an offer, invoice, payment or payout.

[Proposal schema](../../src/vjstv/schemas/v1/agency-project-proposal.schema.json) · [Report schema](../../src/vjstv/schemas/v1/agency-project-report.schema.json)

## Offline verification

```sh
make check PYTHON=python3.12
make demo PYTHON=python3.12
make check-schemas
PYTHONPATH=src:tests .venv/bin/python -m evals.agency.project_schema_replay
```

The optional integration replay uses the real policy, briefs, calendar,
matching and financial scenario contracts from their pinned branches.
It compares two independently calculated contributions for the same draft,
then checks that a calendar conflict and revoked mandate block access.
The review records and all fixture amounts are synthetic.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
git archive 5156073 src/vjstv/agency/policy.py | tar -x -C "$integration_dir"
git archive 4de3545 src/vjstv/agency/briefs.py | tar -x -C "$integration_dir"
git archive 7500891 src/vjstv/agency/roster.py src/vjstv/agency/calendar.py \
  tests/test_talent_calendar.py tests/fixtures/talent/calendars.v1.json | tar -x -C "$integration_dir"
git archive b95863e src/vjstv/agency/matching.py src/vjstv/agency/team_matching.py | tar -x -C "$integration_dir"
git archive a2e4845 src/vjstv/commercial | tar -x -C "$integration_dir"
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.agency.project_workflow_replay)
```

[Policy PR](https://github.com/VJsTV/model/pull/115) · [Brief PR](https://github.com/VJsTV/model/pull/122) ·
[Calendar PR](https://github.com/VJsTV/model/pull/125) · [Matching PR](https://github.com/VJsTV/model/pull/127) ·
[Commercial engine PR](https://github.com/VJsTV/model/pull/120)
