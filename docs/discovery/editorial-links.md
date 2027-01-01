# Optional public editorial references

The offline adapter accepts public, versioned VJs Mag article and research
references. It decorates an existing discovery response with a separate
editorial link list. The underlying result is identical when the adapter is
disabled, the publisher feed is unavailable, an article is removed or a
reference is too old. No publisher client, credentials, database, shared
identity session or model memory is used.

Each row binds an opaque publisher namespace and reference sequence to an
exact VJs TV asset, revision and canonical creator. Public reference IDs are
optional. The caption-free link projection contains only currently reviewed
public metadata and reference evidence IDs. It checks both the submitted
URL and the last verified destination against the owner's exact HTTPS host
allowlist. It rejects credentials, custom ports, query strings, fragments
and unsafe paths. The current snapshot is authoritative for public link
corrections. A newer removal or a conflicting record at the latest sequence
suppresses the link. The default freshness limit for a checked link is
seven days, bounded by the publisher record's expiry.

Article or research records authorize link display only. An optional
separate embed decision requires a current grant naming the exact reference
sequence, destination, asset and revision plus an independently admitted
proof. A trusted owner policy supplies the live decision. The adapter
never creates an embed or follows a network redirect. Verify current
destination and rights in the reviewed publication process before use.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_editorial_links.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[External reference schema](../../src/vjstv/schemas/v1/editorial-reference.schema.json) · [Editorial view schema](../../src/vjstv/schemas/v1/editorial-discovery-view.schema.json) · [Synthetic reference](../../tests/fixtures/discovery/editorial-links.v1.json) · [Issue #41](https://github.com/VJsTV/model/issues/41)

The TV reader also requires a live `reference_current` callback for the exact
row and revision. Keep removals and sequence decisions external to the saved
reference snapshot. A restored export then remains subject to current
authorization, including an independently rechecked embed decision. No live
publisher call is needed, and an unavailable authority hides optional links.
