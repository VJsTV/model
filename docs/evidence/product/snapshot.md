# Read-only product snapshot v1

`vjstv.product.ProductSnapshot.parse` accepts a caller-provided JSON object
with `schema_version` set to `"1"`, `repository` set to `"VJsTV/website"`, a full
Git commit SHA in `revision`, and an `observations` array of up to 256 records.
Each observation has a `kind`, an explicitly versioned public `EvidenceRef` in
`evidence`, and a reviewed, sanitized `summary` of up to 1,000 characters.
Locators use repository-relative `path#Lstart-Lend` and a full commit SHA in
the evidence revision. IDs must be unique within the snapshot.
Use the [JSON Schema](product-snapshot.v1.schema.json) to validate the wire
shape. The Python parser also checks unique IDs and ordered line ranges.

| Observation kind | What it represents | Returned by `read_source` |
| --- | --- | --- |
| `source` | What the pinned code or configuration declares | Only with a matching commit and current approval |
| `documentation` | What a README or other product document claims | No |
| `generated` | A tracked or locally generated artifact | No |
| `historical` | A claim captured for later reconciliation | No |
| `build` | An independently observed build outcome | No |

Pass the current reviewed revision and a live admission callback to
`read_source(evidence_id, current_revision=..., allowed=...)`. The callback
must return `True` for the evidence and caller's current purpose. The method
returns the existing `(EvidenceRef, text)` shape or `None` if evidence is
unavailable. Recheck through this boundary on every read so an old snapshot or
withdrawn authorization stops serving evidence.

Repository access, snapshot review and selection of the current revision belong
to the host caller. The contract handles local data only. Keep deployment and
playback receipts in their respective product and broadcast lanes, where
independent verification can bind them to a serving revision and time.

The [synthetic snapshot fixture](../../../tests/fixtures/product_snapshot_v1.json)
and `tests/test_product.py` exercise a stale README, tracked output, an old
audit claim, a missing binding, green CI with unknown deployment, source drift
and access withdrawal.
