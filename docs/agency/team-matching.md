# Constrained teams and matching replay

`TeamMatcher.staff_project` shares the artist/project eligibility checks
and preference scores. The solver searches the least flexible roles first
and maximizes filled roles, then evidenced fit, then remaining budget.
It uses exact same-currency minor-unit quotes including performer fees,
travel and additional costs, plus fixed project costs. Distinct artist
cards may still represent the same underlying person. The solver rejects
overlapping people, duplicate artist assignment and shared-equipment
demand beyond the approved capacity. It returns explicit unfilled seats,
reviewable alternatives and cited rejection reasons. The bounded-search
flag reports a search cutoff or evidence invalidation.

The owning host must check joint availability for the exact proposed
team. The calendar adapter binds the plan to the selected project
revision, underlying people and each required equipment unit, then uses
the coarse read-only availability interface. Where roles request an
equipment group, the host maps each calendar unit to its approved group.
An omitted unit leaves the team in review. No hold, booking, alternative payment, outreach,
or creative use is created by a shortlist. Rechecks confirm the same
team evidence and individually approved pair decisions immediately
before returning a recommendation. [Ranking contracts](matching.md) · [Team result schema](../../src/vjstv/schemas/v1/agency-team-results.schema.json)

## Frozen synthetic comparison

Judgments were committed before the matcher and carry an explicit
synthetic snapshot and checksum in the report. Rankings never consume
those judgments or advertiser spend. This suite contains eight ranking
cases, six with relevant judgments, two cold-start cases and two
team cases. The team denominator contains one judged-feasible case.
Diversity is the mean unique groups per nonempty top-five list. A group
is the project kind or approved creator grouping. Unsupported items
include explicitly denied fixture candidates, missing decision or reason
evidence, and invalid complete teams.

| Mode | Recall@5 | nDCG@5 | Cold-start Recall@5 | Cold-start nDCG@5 | Diversity@5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Deterministic | 1.000 | 0.984 | 1.000 | 0.968 | 0.833 |
| Lexical | 1.000 | 0.989 | 1.000 | 0.996 | 0.800 |
| Local embedding fixture | 0.958 | 0.990 | 1.000 | 1.000 | 0.767 |

The exact search found the one feasible façade team in every mode.
Sequential greedy assignment missed it in every mode. Shared equipment
left one role unfilled in the second case. All modes produced zero
unsupported recommendations in this replay, and changing synthetic
advertiser spend left both rankings and staffing unchanged. Local cosine
uses frozen synthetic feature vectors. It missed one of nine judged
artist-to-project opportunities. Rules and lexical missed zero. All
three lanes found all seven judged project-to-artist recommendations and
all six relevant items across the two cold-start cases. The report
counts missed references per query and checks each complete team's
verified roles, skills, distinct members, costs and equipment.

Native embedding inference and learned reranking are both
`NOT_EXECUTED` pending approved weights and independent evaluation
data. These are development results. Production model
selection and promotion require independent qualification.
[Frozen cases](../../evals/agency/matching-cases.v1.json) · [Independent evaluation issue #70](https://github.com/VJsTV/model/issues/70)

```sh
PYTHONPATH=src python3.12 evals/agency/matching_replay.py
PYTHONPATH=src python3.12 -m unittest discover -s tests -p 'test_agency*matching.py' -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

## Pinned optional integration replays

The agency replay uses the real policy, watchlist, brief, roster, and
calendar contracts from their pinned branches. It checks both directions,
a calendar-checked partial assignment, and suppression after rights
withdrawal. The embedding replay exercises the actual local
`FixtureEncoder` and verifies fallback after revoking the model pin.
The dependencies remain independently reviewable.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
git archive 5156073 src/vjstv/agency/policy.py | tar -x -C "$integration_dir"
git archive cae2231 src/vjstv/agency/briefs.py src/vjstv/agency/opportunities.py \
  tests/test_agency_briefs.py tests/fixtures/opportunities/project-briefs.v1.json |
  tar -x -C "$integration_dir"
git archive 7500891 src/vjstv/agency/roster.py src/vjstv/agency/calendar.py \
  tests/test_talent_calendar.py tests/test_talent_roster.py tests/fixtures/talent/calendars.v1.json \
  tests/fixtures/talent/roster.v1.json | tar -x -C "$integration_dir"
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.agency.matching_integration)

embedding_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$embedding_dir"
git diff --name-only --diff-filter=AM -z b7490b6..2c49d5e -- src/vjstv |
  xargs -0 -r git archive 2c49d5e | tar -x -C "$embedding_dir"
(cd "$embedding_dir" && PYTHONPATH=src python3.12 -m evals.agency.matching_integration --embedding)
```
