# Team availability and simulated reservations

The local calendar ledger consumes admitted availability and busy
windows for canonical person and equipment IDs. Explicit coverage is
required for the whole occupied interval. Missing, stale, withdrawn,
or incomplete calendars require confirmation. The matching surface emits
only `available`, `unavailable`, or `needs_confirmation` for the
authorized plan. A collision never identifies another tenant, project,
booking or calendar owner. Use globally canonical person and equipment
IDs from trusted identity and resource directories.

## Production and travel time

A plan pins the exact project brief revision. Use the brief adapter with
approved durations for every known installation, rehearsal, show, and
teardown milestone. Missing required times or contradictory evidence
remain unresolved. Intervals are positive, half-open UTC ranges with
their original IANA zone retained. Local times in a repeated hour require
an explicit DST fold. Nonexistent wall times are rejected.

The footprint spans first setup through final teardown, including gaps
for the reserved team. Each resource has explicit before/after travel and
recovery buffers. Unknown buffers require clarification. A person's
neighboring onsite itineraries at different sites also require an
admitted transfer-time rule. Remote work is still checked against
existing travel, recovery and work intervals. Keep international
itineraries external to Git and provide exact amounts or explicitly
unknown durations. A studio reservation lists actual authorized team
members and equipment.

## Offline reservation lifecycle

- Hold checks all people and equipment in one SQLite write transaction.
  A priority option converts an existing hold and does not displace
  someone else's reservation. Both expire on their exact UTC cutoff.
  Global resource conflicts are enforced even across tenant-scoped
  authorized views.
- Prepare person confirmation terms with the opaque plan and calendar
  revision pins. Confirmation rechecks current calendars, project,
  authority, and every person's independent approval. If any member is
  missing, stale or declined, the full provisional bundle is released.
  A changed project or calendar revision needs a fresh hold and
  approval. An owner can release a provisional bundle or cancel a
  confirmed simulation.
- Each command compares the expected bundle version. An exact replay
  returns a historical receipt without mutating state. Current
  availability must be queried independently. No receipt constitutes a
  commercial booking or an authorization to notify a client or artist.

The authority adapter reuses current Session 19 project permissions.
Viewing requires scoped FIT or AVAILABILITY access and writing requires
the draft action for every person. The trusted host independently
authorizes equipment and provides scoped simulated confirmations.
Human and product booking integrations require separate authorization.
[Issue #59](https://github.com/VJsTV/model/issues/59) · [Talent roster issue #58](https://github.com/VJsTV/model/issues/58) · [Agency policy #115](https://github.com/VJsTV/model/pull/115) · [Project brief #122](https://github.com/VJsTV/model/pull/122)

## Rehearse locally

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_talent_calendar.py -v
PYTHONPATH=src:tests python3.12 -m evals.agency.talent_calendar_replay
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[Calendar fixture](../../tests/fixtures/talent/calendars.v1.json) · [Plan schema](../../src/vjstv/schemas/v1/agency-booking-plan.schema.json) · [Command schema](../../src/vjstv/schemas/v1/agency-booking-command.schema.json) · [Receipt schema](../../src/vjstv/schemas/v1/agency-booking-receipt.schema.json)

To replay the owning brief and agency authorization interfaces, use a
disposable overlay of the pinned branches.

```sh
integration_dir=$(mktemp -d)
git archive HEAD | tar -x -C "$integration_dir"
git archive 5156073 src/vjstv/agency/policy.py | tar -x -C "$integration_dir"
git archive 4de3545 src/vjstv/agency/briefs.py tests/test_agency_briefs.py \
  tests/fixtures/opportunities/project-briefs.v1.json | tar -x -C "$integration_dir"
(cd "$integration_dir" && PYTHONPATH=src:tests python3.12 -m evals.agency.talent_calendar_replay --authority-replay)
```
