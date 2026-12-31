# Agency project journal

The private, append-only project journal records an opportunity lead, a qualified
brief, a reviewed shortlist, team availability, an internal draft, artist and
client reviews, production, delivery, final acceptance, reconciliation and archive.
Each command carries a project revision, expected journal sequence, an idempotency
identifier and reviewed evidence. The authenticated principal comes from the
host. Use an owner-only directory outside Git for persistent journals.

The owner assigns responsibility codes, due dates, dependency order and technical
check identifiers. The planned artists, client and independent reviewer each
review the same proposal digest. A decline blocks production. Before production,
the journal checks current evidence and authorization again, including reviewer
access and the expiry of the availability probe. Production is a planning state
in this journal. It does not reserve a calendar or create a booking.

A change order increments the revision and clears the shortlist, availability,
draft, reviews and pending deliveries. Previously accepted deliverables and
their original commercial proposal references are retained. The change order
cannot rewrite their milestone contract. Cancellation records a reason and
preserves the accepted work for an estimate. Reconciliation pins the reviewed
estimate digest before archive. The journal stores no payment or invoice state.

A transaction serializes concurrent writers and returns the original receipt
for an authorized retry of identical input. Historical approvals remain audit
records. Current views and new transitions require the host's current authority.
A host that restores the database must use current policy and withdrawal inputs.
The SQLite journal assumes an owner-controlled filesystem.

[Issue #61](https://github.com/VJsTV/model/issues/61) · [Event schema](../../src/vjstv/schemas/v1/agency-project-event.schema.json)

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_agency_projects.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```
