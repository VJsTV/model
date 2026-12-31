# Investigate a synthetic broadcast status regression

Run this example with Python 3.12, Git, and the existing non-root Linux sandbox with libseccomp. It uses a disposable
synthetic checkout, a private SQLite index and history store, and a deterministic quote selector through the local
inference gateway. The source fixtures contain synthetic code, diagnostic text and metadata.

```sh
PYTHONPATH=src python examples/engineering/status_demo.py > /tmp/vjstv-status-report.json
PYTHONPATH=src python examples/engineering/status_demo.py --failing-patch
PYTHONPATH=src python examples/engineering/status_demo.py --without-review
```

The [report](status-demo.v1.schema.json) starts with a digest-bound CI failure and resolves its source and test
locations at the exact synthetic Git revision. A route lookup links `/api/stream/status` to its synthetic handler.
The failure location and the `channel_status` symbol identify the status policy. Lexical search also retrieves an
outdated README. The reviewed historical README claim appears only in the archive. The gateway quotes the live
status predicate and the test for inclusive event dates with exact revisions and line ranges. The playback and
missing route questions abstain. A separate metadata-only Drive fixture has denied rights and dispatches no model request.

The registered sandbox oracle checks all four combinations of heartbeat freshness and frame advancement. The baseline
passes three assertions and fails when the heartbeat is fresh and frames are stalled. The scoped repair proposer binds
its edit to the cited `return heartbeat_fresh` line and the original blob digest. The sandbox exports a unified diff
and reruns the same four assertions on the proposed bytes. All four pass with the proposed fix. The deliberate
`--failing-patch` variant still fails a regression. The original checkout stays clean.

The impact report links the affected Python regression test to its source. Its recommended repository and API checks
retain `not_run` status. The sandbox receipts establish behavior of the synthetic function within the fixture matrix.
Deployment and playback remain unobserved. [CI reproduction guide](../../docs/engineering/ci-reproduction.md)

The checked-in review fixture models an independent reviewer by binding a distinct reviewer ID to a fixed archive and
repair record digest. The verified repair record includes the symptom, cause, expected behavior, exact source citation,
patch digest and matched before/after test receipts. With `--without-review`, the tests still pass and history withholds
the repair. The example then points the current-source authority at a second Git revision awaiting admission and
confirms that both the former answer and the repair are unavailable through live recall. [Engineering memory](../../docs/architecture/engineering-memory.md)

Run `make check`, `make check-schemas` and `make demo` for the shared repository checks. The rehearsal is public,
synthetic and deterministic. A product-source run needs approved artifacts and a real independent review. The handoff
uses the merged source, gateway, sandbox and memory contracts so follow-on qualification can replay the same fixture.
[Engineering integration issue #17](https://github.com/VJsTV/model/issues/17)

## Independently check a proposed repair

The qualification command exercises additional deterministic repair candidates
against separately registered assertions. It reports diagnosis accuracy,
confirmed fixture behavior, abstentions, and proposal quality with sample
counts. See the [CI qualification guide](../../docs/engineering/ci-reproduction.md).

```sh
PYTHONPATH=src python3.12 examples/engineering/repair_qualification.py --require-complete
```
