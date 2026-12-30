# Shared wire contracts v1

The wheel ships JSON Schema Draft 2020-12 documents under
`vjstv/schemas/v1/` for evidence, grant decisions, model requests, model results
and traces. Register the bundled schemas by their `$id` to resolve references
offline.

| Contract | Validation |
| --- | --- |
| Evidence reference | Opaque evidence ID and revision, bounded locator, classification and explicit review flag |
| Grant decision | `ALLOW`, `DENY` or `REVIEW`, a reason and an optional opaque grant revision |
| Model request | Bounded task and evidence IDs, trace ID and the existing engineering purpose |
| Model result | Original trace ID, provider, answer and citations. Abstentions carry zero citations |
| Trace | Same trace ID and provider as the result, outcome code, and the evidence IDs and revisions used for grounded output |

Use the typed `parse` methods at JSON boundaries. They reject unknown fields and
versions with `ContractError`. The wire format always declares `schema_version`.
The existing `EvidenceRef.parse` also accepts older caller objects that omitted the
version and treats them as v1. A schema-valid evidence reference describes metadata.
Access and reuse still depend on current admission, review and rights decisions.

Reuse a request's opaque trace ID through the response, and keep it free of
identifying information. A trace contains revision pins and an outcome code.
The fixture gateway emits traces only for the evidence it actually cites.

Run `make check` for the Python boundary checks and `make check-schemas` after
`make setup` to validate the same synthetic vectors against the published schemas.
Use `vjstv demo --trace` to see a grounded answer and an abstention.
