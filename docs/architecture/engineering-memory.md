# Engineering memory

Engineering memory stores reviewed claims, decisions and repair records in a private local SQLite database. A
[version 2 record](engineering-memory-record.v2.schema.json) pins evidence IDs, source revisions, exact locators
and the SHA-256 digest of each excerpt. Its statement must appear verbatim in at least one pinned excerpt.
The review authority confirms the receipt, its independent reviewer and `Record.review_digest()` over the
record’s canonical JSON. The digest includes the author, reviewer, evidence and claimed outcomes. Persist
authorized review and test receipts in the caller’s trusted store and provide live verification callbacks.

| Assertion | Current recall | History |
| --- | --- | --- |
| `verified_source` | Current admitted source and live review interval | Exact historical source if still admitted |
| `observed_runtime` | Pinned evidence plus a separately verified observation receipt | Exact original evidence and observation receipt |
| `proposed` | Excluded | Available with a valid evidence grant |
| `historical` | Excluded | Available with a valid evidence grant |

`RepositoryIndex.lookup_source` returns current code and configuration evidence for source assertions.
A README can be recorded as a historical assertion. The archive reports whether a decision refers to
past source, was superseded, or has an expired review. Both APIs consult current consent and reviewer
authorization. Supersession stays within a scope, kind and topic. Contradictions cause recall to abstain
and return the reviewed alternatives with their evidence pins. The caller can query independent topics.

A repair records a symptom, a cause, expected behavior, a patch digest and a matched pair of trial receipts.
The first receipt covers a failing baseline. The second covers the same regression fixture and revision
with the proposed patch digest. The test verifier checks both receipts against an independent record.
A failed repair stays in the archive and is excluded from current recall. Repairs with different causes
can be retrieved as alternatives. Integrate with controlled fixture execution by letting the verifier
resolve the redacted trial receipt IDs to the independently reviewed sandbox results.

## Withdrawal and recovery

Use `RevocationLog` in a separate private database. The owner checkpoint is a count and digest of its
ordered withdrawal events, published through a separate trusted channel outside memory and index backups.
Only an authorized owner event can withdraw a record ID, evidence ID, reviewer or receipt ID. `revoke`
commits the event and returns the checkpoint for publication. Reads fail closed during the interval before
publication or when a restored log differs from the live checkpoint. Treat a failed publication as an
authority outage and reconcile it from the owner’s approved event and last published checkpoint. Restoring a
memory or index backup always requires the current checkpoint, live source revision and live source grants.
Keep the checkpoint outside the restoration domain. Restore retains the history available in that backup and
may omit later records. Withdrawal survives an older memory copy and an older withdrawal journal fails closed.

The legacy fixture-only API and payload remain readable in their original mode. Stores configured with a
withdrawal authority require v2 review receipts for recall. Re-admit older records through independent review
before relying on them in checkpointed memory. Keep private conversations, personal data and raw test output
outside the store and Git.

Run `PYTHONPATH=src python -m unittest discover -s tests -p test_engineering_history.py -v` to replay the
synthetic corpus and restore cases. The tests cover outdated documentation, historical decisions, duplicate
import, scope-specific contradiction, independent review, multiple causes, failed trial, expired consent,
a renamed handler and a stale withdrawal journal. Run `make check`, `make check-schemas` and `make demo`
for the repository-wide checks. [Repository source index](../evidence/repository/index.md)

## Reusing reviewed repair history

Use `repair_hints(scope, symptom, now, topic=...)` when a new diagnostic
reports a known symptom. It matches normalized symptom text within the
requested scope and returns independently reviewed, successful records.
Current examples appear first. Past-source examples carry their archive
status, original evidence pins and test receipts. Failed, superseded,
expired, revoked and unreviewed examples are outside the results. Different
causes can remain useful alternatives. Conflicting statements or expected
behavior for the same topic, cause and revision produce ambiguity for that
cause.

Use a hint to choose what to inspect or test against current source. A historic
patch needs a new, revision-bound proposal and regression receipt before
review. The hint lookup applies the same live grants, reviewer verification
and withdrawal checkpoint used by the archive. [Engineering memory issue #11](https://github.com/VJsTV/model/issues/11)
