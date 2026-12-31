# Rights-gated offline processing

The ingestion service uses a private SQLite job ledger and the owner-only local
object store. It accepts a typed source asset, declared container, finite recipe,
and matching rights requests for analysis and editing. The requests use
`/offline/media` and `media_processing`. The current rights engine evaluates
each action separately. The caller also verifies the exact asset to rendition
binding against its current approved catalogue and admits source evidence.
An external catalogue reference can be recorded by opaque ID for review.
This service does not fetch it.

`Pipeline.submit` creates an idempotent job. Its ID pins input bytes, scope,
recipe, and grant revision. A leased worker moves through quarantine, validation,
processing, and output verification. It copies bounded, checksum-verified bytes
into a disposable private directory. An operator-supplied scanner must clear
quarantine before probing. A mismatch between an admitted declaration and a
measurement creates a hold and a private review record with both observations.

The ledger bounds queued work, concurrent leases, and crash recovery attempts.
A recovered worker gets a new token. An expired or cancelled worker cannot commit
a ready receipt. Restarted workers reap recorded quarantine directories after
their leases expire. During work the supervisor checks the pinned rights decision
and the asset binding. Policy changes, lease loss, deadline expiry, and cancellation
stop processing. A derivative becomes ready only after independent validation,
checksum-verified storage, quarantine cleanup, and a final live authorization
check. Held jobs require an explicit retry and still pass the scanner again.

Use `Pipeline.receipt` and `Pipeline.open_derivative` to access authorized results.
The latter rechecks approval on each bounded read. Revocation or invalid storage
disables access. The object store is private to the worker and trusted broker.
There is no publication or delivery integration. An interrupted storage commit
may leave immutable, unreachable bytes in the private store. An operator can
review unreferred objects under the storage retention policy. The job ledger
does not delete original media.

The [job receipt](../../src/vjstv/schemas/v1/media-job-receipt.schema.json) pins
the rights policy checkpoint, evidence revisions, input and output checksums,
recipe and isolation build. It remains a private processing record. Synthetic
tests cover denied and external-only intake, quarantine holds, conflicting
metadata, job replay, cancelled or withdrawn work, and corrupt storage. The
optional native tests also run the complete workflow with generated patterns
and silence.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_offline_media_jobs.py -v
VJSTV_TEST_MEDIA_RUNTIME=1 make check
make demo
make check-schemas
```

[Worker setup](worker.md) · [Issue #25](https://github.com/VJsTV/model/issues/25)

The job identity also pins the complete source declaration. A correction to
the source evidence revision or declared metadata enters quarantine as a new
job, even if the media bytes and transformation recipe match a previous
result. New receipts include the exact admitted source evidence revision.
