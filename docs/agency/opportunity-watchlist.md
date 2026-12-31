# Reviewed opportunity watchlist

The watchlist reads through an owner-registered, read-only source adapter.
A source registration binds tenant, source ID, authority evidence, expiry
and a freshness window. The host checks current source and exact notice
evidence before import and before opening a stored document for
projection. The default adapter replays captured fixture pages. A future
source adapter must supply currently admitted revisions and stable
organizer, edition and brief identifiers. It must supply new evidence
when a previously closed listing reopens.

## Intake, refresh and review

- Source families cover festival and open-call registers, commissions,
  venue intake, tenders, agency briefs and direct referrals. An explicit
  source category or bounded title and format terms classify festivals,
  residencies, projection and immersive work, institutions, commissions,
  touring, procurement and direct requests. Classification still
  requires human review.
- Successful complete batches are applied atomically. Repeated pages
  and unchanged records are idempotent. Explicitly verified new
  observations of unchanged material extend freshness. A lower
  revision cannot roll back a decision. A reused revision with changed
  content is quarantined pending a new revision.
- Deduplicate using the organizer, recurring edition, and brief identity
  resolved by the source intake process. Cross-posts retain distinct
  evidence. Conflicting required statements, such as a divergent
  deadline or budget, surface cited clarification questions and block
  watchlist inclusion. A current closure, cancellation or dispute
  blocks the group until its evidence is revised. Inactive, expired,
  stale and unauthorized items leave matching results.
- Call `inspect` as a scoped reviewer to see the candidate and any
  clarification questions. Review approval is bound to the exact
  candidate revision, an opaque proof reference and expiry. Changes
  to source revisions, evidence or extracted terms require review
  again. Callers must store any private material in the owner's
  local index. The watchlist creates no search corpus outside that
  boundary.

## Matching handoff

The matching agent calls `Watchlist.matching` with a server-established
tenant, authenticated manager, creator ID, and verified applicant
country, type and skills. The host checks current creator opt-in
independently. `agency_authorizer` connects the existing #55 policy
using a current, action-bound project context with the `matching`
purpose and both `fit` and `brief` scopes. The engine rechecks project
access and source permissions as it releases the view. Eligibility
compares explicitly published applicant requirements against the
verified creator profile. Missing material terms and unresolved
eligibility go to human review. Downstream matching owns feasibility
checks such as artist availability, budget sufficiency and visual
fit.

Pass a `DiscoveryQuery` to search by industry category, venue country,
advertised budget range and artistic terms. Multiple categories or countries are
alternatives. All supplied artistic terms must appear in reviewed brief
fields after case and accent normalization. Budget ranges include their
endpoints and must overlap in the same currency. An overlap is a sourcing
signal and still needs a reviewed quote and feasibility check. Venue country
and applicant eligibility are evaluated independently. Results cite the
facts behind each selected facet. `source_fresh_until` and `refresh_due`
let a manager review the source separately from the submission deadline.

Each active item carries its project revision, cited brief, published
eligibility explanation, human review reference, confidence,
deadline state and next review time. Near-deadline items are marked
in the returned view. The next review time is the earliest of
deadline, source freshness, source authorization expiry, and review
expiry. No scheduler, outreach, application or external messaging
is enabled. [Agency authorization #115](https://github.com/VJsTV/model/pull/115) · [Matching issue #60](https://github.com/VJsTV/model/issues/60)

## Offline replay

```sh
PYTHONPATH=src python3.12 evals/agency/opportunity_replay.py
PYTHONPATH=src python3.12 -m unittest discover -s tests -p 'test_agency*.py' -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

Ten captured notices resolve into nine distinct projects. Replaying all
sources adds zero records. The opted-in fixture artist sees eight
reviewed opportunities, including a closing-soon festival. The
country-restricted tender is ineligible for that profile. Tests also
cover divergent copies, source interruption, stale and cancelled
notices, reopen review, and loss of opt-in or access. The
[pinned authorization replay](../../evals/agency/opportunity_authority_replay.py)
exercises the owning policy from #115 and demonstrates that a manager's
mandate revocation removes the opportunity.

```sh
PYTHONPATH=src python3.12 -m evals.agency.opportunity_authority_replay
```

[Source replay fixture](../../evals/agency/opportunity-sources.v1.json) · [Notice schema](../../src/vjstv/schemas/v1/agency-opportunity-notice.schema.json) · [Watchlist schema](../../src/vjstv/schemas/v1/agency-opportunity-watchlist.schema.json) · [Opportunity discovery issue #57](https://github.com/VJsTV/model/issues/57)
