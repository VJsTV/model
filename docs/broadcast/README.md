# Broadcast control-plane simulator

The offline scheduler accepts immutable, half-open schedules, validates channel
and asset references, and proposes apply operations. Times are normalized to UTC
before ordering. A repeated local hour with two different UTC offsets denotes
two separate instants.

Use `tick(channel, now)` to propose an apply and `pending_operation(channel)`
to obtain its versioned operation identity. An `ApplyReceipt` echoes that
operation, including channel, revision, generation, slot, asset and lease,
and identifies the authorized apply reporter. Successful acknowledgments
record the applied operation. Expired, mismatched and out-of-order receipts
leave the active attempt unchanged. Exact replay of a recent receipt is a
duplicate. Older replays remain harmless once outside the duplicate window.

Use `observe(report, now)` with a separate authorized playback reporter and
the exact applied operation. A fresh, playable frame window with increasing
frame counters is required for `LIVE`. Read `status(channel, now)` at the
point of use so expired playback evidence or a slot change cannot maintain a
live status. The per-channel applied and observed revisions preserve different
evidence. The retired boolean acknowledgment and observation calls cannot
supply revision-bound evidence.

The scheduler receives explicit admission callbacks for the synthetic reporters.
The [offline release gate](../security/release-policy.md) owns signed manifest
checks and independent deployment evidence. These fixtures never connect to
broadcast hosts or interact with media services.

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_broadcast.py -v
```

[Operation schema](../../src/vjstv/schemas/v1/broadcast-operation.schema.json) · [Apply receipt schema](../../src/vjstv/schemas/v1/broadcast-apply-receipt.schema.json) · [Issue #53](https://github.com/VJsTV/model/issues/53)
