# Cited project brief normalization

The offline parser reads bounded, already-admitted project text. It
recognizes explicitly labeled fields in English and French. Values are
interpreted as data. Unlabeled prose does not create claims or instructions.
A fact records its normalized value, priority and the evidence ID, source
revision, payload SHA-256 and one-based source line for each supporting
statement. A clarification about a missing label points to the document
rather than inventing a source line.

Locations use city and country code. Deadlines and production milestones
use an ISO timestamp with an explicit UTC offset or a unique wall time in
the document's labeled IANA zone. Ambiguous and nonexistent times, including
DST transitions, stay unresolved. Date ranges use inclusive calendar days
written `YYYY-MM-DD..YYYY-MM-DD`. Budgets use a supported three-letter
currency code and an exact decimal amount or range. Required and preferred
labels are tracked separately. Lists use `|` as a separator, and crew
requirements use stable role IDs with optional counts.

Conflicting dates, budget, deliverables or usage retain citations in
clarification questions. No fee, eligibility, exclusive agreement or
creative use is inferred. Every extracted revision has a deterministic pin
that changes when the admitted source or its evidence changes. Consumers
compare this pin before using a retained quote, recommendation or approval.
`diff` describes material field changes without supplying authority to
generate or approve any downstream action.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_agency_briefs.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[Brief schema](../../src/vjstv/schemas/v1/agency-brief.schema.json) · [Recorded fixture](../../tests/fixtures/opportunities/project-briefs.v1.json) · [Project brief issue](https://github.com/VJsTV/model/issues/56) · [Matching consumers](https://github.com/VJsTV/model/issues/60)
