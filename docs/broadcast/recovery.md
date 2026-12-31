# Channel recovery and playback rehearsal

`RecoveryController` reconciles each channel against the accepted playlist
and checks current release approval, applicable broadcast rights and asset
binding on every dispatch and status read. The controller proposes actions
in a local simulation. There is no host transport.

Apply acknowledgments and independent playback reports have separate machine
actions and must match the authenticated principal, channel and operation.
Only recent, playable frames with advancing counters can produce `LIVE`.
A replacement revision, unavailable release, expired slot, withdrawn grant
or revoked playback reporter removes that basis. A previously applied or
observed revision can remain in the audit record after its live status is lost.

The SQLite rehearsal ledger stores active leases, attempt budgets, applied
receipts, observations and incident episodes. Restarting the authority fences
the prior writer and waits out its outstanding lease. It retains historical
receipts for audit and requires new operation and playback evidence for live
status. Retry budgets are per channel and programming window. Exponential backoff
uses deterministic, bounded jitter. Budget exhaustion or a withdrawn primary can
select a separately authorized fallback within that window. An exhausted or
unavailable fallback requires a stop proposal or operator review. The next
programming window starts with its own budget.

Incidents deduplicate by channel, revision, effective window and code. An
incident is restored only when independent evidence verifies progressing
playback on that channel. A valid fallback can restore channel playback while
the original asset remains unavailable. The incident record includes its owner,
detection and restoration times, and elapsed recovery time. Reports from one
channel never restore another channel's incident.

## Rehearsal

```sh
PYTHONPATH=src:tests python -m evals.broadcast.recovery_rehearsal
make check
make demo
make check-schemas
```

The versioned fixture starts three synthetic channels, freezes one and applies
an approved slate there. The other channels retain their verified state. The
disrupted channel regains verified playback two simulated seconds after detection
under the fixture's single-attempt primary budget. This is a deterministic
control-plane result, with no production availability or recovery estimate.

[Rehearsal schema](../../src/vjstv/schemas/v1/broadcast-recovery-rehearsal.schema.json) · [Scheduler recovery #34](https://github.com/VJsTV/model/issues/34) · [Playback health #35](https://github.com/VJsTV/model/issues/35)
