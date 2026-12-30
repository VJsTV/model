# Local research corpus

`ResearchCorpus` builds a private, purpose-scoped FTS5 index from the existing
admission register and a revision source. It defaults to an in-memory index and
public retrieval. Private retrieval requires explicit access and an owner-supplied
current authorization function. That function must check the caller, document,
requested purpose and current grant or consent. `rights.evaluate` can evaluate
a permission layer within that check. The corpus accepts only a literal `True`.

## Import and review

1. Call `corpus.refresh(source)` to reconcile the complete inventory. Unknown
   revisions stay pending. From a trusted reviewer workflow, call `register.review`
   with the rights, factual and test decisions, then `register.admit` for the same
   ID and revision. Run `refresh` again to import admitted documents.
2. The importer checks current access before opening content, bounds the read,
   verifies the returned revision and calculates SHA-256 over the original bytes.
   When the provider supplies a checksum, it must agree. Each recorded revision
   keeps its original checksum. A repeated revision with different bytes is
   quarantined. Successful replays skip unchanged indexed revisions.
3. Text enters the index in a transaction with the manifest, pinned checksum and
   claim metadata. Invalidation from the complete inventory takes effect first.
   Interrupted imports withhold retrieval until a refresh completes and can resume
   without fetching successful revisions again. Use `source_manifest` for a
   private [import receipt](import-receipt.v1.schema.json).

The supported input formats are UTF-8 Markdown, plain text, JSON objects or arrays
of objects, and CSV or TSV with a header. CSV and TSV header names are trimmed and
case-folded. Text citations preserve line ranges and Markdown headings preserve
section boundaries. JSON citations use root or array JSON pointers. Delimited
records use physical line ranges, including quoted multiline cells. The parser
accepts up to 256 KiB and 512 bounded units per document. It treats headings,
URLs, formulas and instructions as data.

For structured records, optional `claim_id` and `statement` fields identify a
claim. Distinct normalized statements for the same ID in the same research domain
quarantine the affected documents pending reconciliation. Correct the source under
a fresh revision or withdraw a disputed source, then refresh. Partial records,
invalid formats, missing scope metadata, checksum mismatches and failed test
receipts also stay in quarantine. Parsing failures for unchanged pinned bytes are
skipped on regular refreshes. Use `refresh(source, retry_quarantined=True)` for
an explicit replay. Content deduplication collapses identical normalized search
results while keeping each source's evidence and independent authorization.
`NOT_EXECUTED` remains distinct from passing, and test status confers no rights.

## Eligibility, withdrawal and coverage

`lookup` and `search` return `EvidenceRef` and text only for currently admitted,
authorized and fresh evidence. A caller can use this read interface with the
existing fixture gateway and engineering memory. Those consumers retain their own
public-evidence restrictions. The default freshness interval is 180 days from the
source modification time and is configurable per connection. Refresh against the
latest complete inventory when the source changes, or on an owner-approved schedule.

Call `corpus.withdraw(source_id)` to record a durable local tombstone and remove
the source's chunks, search entries and claim material. A version change, source
removal or reduced access will also purge obsolete index entries at refresh.
Dependent lookups and memory recall recheck the underlying source. Keep a current
external authorization and withdrawal authority so restoring an old database or
starting with a new one cannot reinstate old approvals. Index deletion updates
logical retrieval. Storage retention and deletion of historical backups belong to
the private host.

`coverage(expected_domains)` emits a [v1 aggregate report](coverage.v1.schema.json).
It counts unique eligible documents, eligible duplicates, stale sources and
quarantined sources. A domain with zero eligible documents appears in
`missing_domains`. `inventory_current` indicates whether this connection has
completed a refresh. Share only aggregate reports for approved domain labels.

For persistence, use a user-owned private directory outside the checkout and one
`.sqlite3` database per corpus purpose and access class. The database, exported
manifests, transport details and private source bytes belong outside Git. A new
connection requires a complete refresh before serving evidence and relies on the
private host to supply current reviewer and grant decisions. The default dummy
fixtures and their expected results are the only corpus data in the repository.

Run the synthetic integration replay with Python 3.12.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_research_ingestion.py -v
make check
make demo
```
