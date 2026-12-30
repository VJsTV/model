# Research inventory and admission

`AdmissionRegister.reconcile` reads a complete paginated metadata inventory before
replacing the current snapshot. Identical repetitions of a source record collapse
by ID. Titles can repeat across IDs. Conflicting metadata for the same ID enters
quarantine; changes to a revision, parent, access class or other provenance fields
require fresh review. An interrupted or cyclic listing leaves the previous complete
register intact. `collect` remains available for earlier metadata merge callers.

The [v1 private source manifest](source-manifest.v1.schema.json) is emitted by
`ResearchRecord.to_manifest()`. Keep manifests outside Git. Source IDs, titles,
parent IDs, modification times, optional opaque author IDs and optional SHA-256
checksums are provenance fields. A missing author or digest is represented as null.
Give each record a domain and a declared supported export format before ingestion.

Use `review` to record independently verified rights, factual review and test
outcome, then `admit` to record the reviewer decision for that exact revision.
A connector response cannot confer admission. `NOT_VERIFIED`, `REVIEW_PENDING`
and `NOT_EXECUTED` are distinct facts. Withdrawal blocks every revision of that
source in the register. Maintain the owner-controlled withdrawal authority across
processes and restores.

## Read-only Drive boundary

`GoogleDriveSource` accepts an owner-selected root ID and a `GoogleDriveReader`
provided by an authorized private host. It traverses immediate children of
verified folders, follows each folder's pagination and bounds the scan. Metadata
with a different parent, a shortcut or an inaccessible entry retains a quarantine
reason. The reader receives only read requests, and must verify membership and
pin the specific revision when returning bounded content. It must signal incomplete
listings or revision changes instead of reporting a successful scan. A read scope
alone does not authorize corpus ingestion or retrieval.

A host can supply Markdown or UTF-8 exports for Docs and explicit CSV or TSV
exports for Sheets when it can bind an export to its source revision and tab.
The current boundary tests synthetic exports. Real credentials, native document
export semantics and reconciliation of owner-selected external candidates require
verification in the authorized private environment.

Run `PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_google_drive.py`
for the synthetic traversal and policy cases. [Research tracking issue](https://github.com/VJsTV/model/issues/3)
