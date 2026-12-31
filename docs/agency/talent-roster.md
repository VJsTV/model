# Opt-in artist and studio roster

The local roster combines current canonical creator identities and direct
production credits with explicitly admitted portfolio segments. A studio
credit conveys no roles to members. Segment use is checked independently
of credit, and stale or ambiguous identity projections are withheld.
Capabilities distinguish verified experience, self-declared capabilities
and inferred tags. Proofs and clip clocks remain attached to the
projection.

The booking-fit check evaluates the current opt-in, named manager,
mandate window, territory, project type, and brand scope. It also checks
travel preferences, brand exclusions, and current coarse availability.
Unknown preferences and stale or missing calendar evidence require
confirmation. Booking fit and occupancy provide no recording, paid media,
endorsement or publication permissions.

The trusted host supplies the exact project, authenticated principal,
approved proposals and current identity/portfolio evidence. The agency
authority adapter checks a project- and creator-bound READ context for
each requested field. A client can receive approved portfolio and fit
fields. Availability details, rates and travel or commercial preferences
require separate authorized fields. The roster returns exact integer
minor-unit rate bands only in an authorized private view. It checks
authority again before releasing the result. A corrected profile is
revisioned, and withdrawing it removes the data from subsequent views
while returning a minimized opaque receipt. The in-memory fixture store
models the trusted writer. A production host would supply its current
private opt-in and tombstone projection outside Git.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_talent_roster.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[Scoped card schema](../../src/vjstv/schemas/v1/agency-talent-card.schema.json) · [Roster issue #58](https://github.com/VJsTV/model/issues/58) · [Agency policy #115](https://github.com/VJsTV/model/pull/115) · [Direct studio credits #99](https://github.com/VJsTV/model/pull/99)

The optional integration replay runs against pinned versions of the
owning code and synthetic production fixtures.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
git archive 0f4bc9f src/vjstv/identity src/vjstv/studios tests/test_production_credits.py \
  tests/fixtures/creative-identities.v1.json tests/fixtures/creative-production.v1.json |
  tar -x -C "$integration_dir"
git archive 5156073 src/vjstv/agency/policy.py | tar -x -C "$integration_dir"
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.agency.talent_roster_integration)
```
