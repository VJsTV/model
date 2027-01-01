# Independent playback and incident rehearsal

The offline evaluator takes revision-bound playback reports, component health
signals and independent recording checks. Every record carries an opaque
evidence ID, an exact broadcast operation, a route, the reporting machine and
the receiver's timestamp. The admission callback must enforce the current
playback or recording grant, the machine's role, the channel and the route.
A playback or recording receipt from the machine that applied the schedule is
rejected. Target windows must come from the current rights and revision
projection. The module has no network client. [Evidence schema](../../src/vjstv/schemas/v1/broadcast-qos-evidence.schema.json)

## Measurement rules

- Availability is verified playable seconds divided by scheduled eligible
  seconds per channel. Half-open windows are clipped to eligibility. Overlapping
  observations count once. Unobserved, conflicting and reset-counter intervals
  lower coverage and do not count as verified outages. An observation covers
  its declared sample only. The default maximum sample is ten seconds.
- Verified picture requires a playable report with advancing decoded frames.
  A constant counter verifies a freeze over that sample. Counter reset is
  unknown. Scheduled replay retains a distinct programme type even when the
  media is playable. Historical totals carry no current live status.
- Startup delay uses an explicit request and an independently verified first
  frame. Pending and contradictory attempts carry no delay. Buffering seconds
  and consecutive buffering episodes require an explicit probe classification.
  Silence is reported only where the schedule expects audio and the probe
  confirms silence while picture progresses.
- API, scheduler, encoder, ingest, CDN and storage signals have separate
  source evidence. Encoder signals may include bitrate and dropped frames.
  Future timestamps and late receipts are rejected. Diagnostic snapshots
  use only clock-valid signals received by the cutoff. Missing or conflicting
  signals are unknown. Signals cannot prove playable picture.
- A recording gap requires an explicit independent continuity check. Unchecked
  intervals and contradictory checks are unknown. Restored recording activity
  closes the incident while earlier missing footage remains a gap.
- Incidents identify owner roles and evidence available at detection.
  Component patterns supply suspected causes and inspection steps. Unknown
  playback does not resolve an incident. The first subsequent verification
  supplies restoration time and the restored route and revision, including
  across a configured failover. Postmortem references are populated by the
  reviewing operator outside this rehearsal.

## Offline QoS benchmark

```sh
PYTHONPATH=src python3.12 evals/broadcast/playback_qos.py
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_broadcast_qos.py -v
```

The versioned fixture covers a delayed and future tick, missing scheduler KV,
frozen picture with a healthy API, CDN failure with healthy ingest, buffering,
silence, missing recording and a switch to an eligible standby. The 20-second
window for channel 2 contains 10 verified playable seconds, 8 verified
unavailable seconds and 2 unknown seconds. Channels 1 and 3 have 20 verified
playable seconds each. Channel 3 carries scheduled recorded programming.
Channel 2 has a two-second synthetic startup delay and its last interruption
restores on the standby four seconds after detection. Synthetic values
describe the replay timeline. Production SLOs require authorized route
baselines and independent operator review.
[Fixture](../../evals/broadcast/playback-qos.v1.json) · [Issue #35](https://github.com/VJsTV/model/issues/35)

Keep probe and operator details restricted. Admission for a live probe,
publication, playback of protected media and access to recordings remain
owner-controlled. The existing recovery rehearsal provides signed schedule,
release, fallback and authority checks for the simulated control plane.
[Recovery rehearsal](recovery.md) · [Incident response](../security/broadcast/incidents.md)

An eligible window can carry an authenticated apply receipt. Once applied,
viewer observations may continue through the authorized playout window even
after the short apply lease ends. The receipt pins the operation and host.
It supplies no playable seconds and cannot vouch for samples taken before
installation. Windows without a matching receipt retain the lease-bound
interpretation used by the original fixtures.

Network and provider signals are separate from encoder and CDN telemetry.
Independent viewer interruption opens each audiovisual incident. Its opening
diagnosis is retained and later evidence can add a revised suspected layer.
Recording checks report missing time ranges separately from independently
read and verified object checksums. A validated checksum alone supplies no
evidence of continuity or playback delivery.

```sh
PYTHONPATH=src python3.12 -m evals.broadcast.diagnosis_rehearsal
```

The versioned replay distinguishes scheduling, source storage, encoding,
contribution network, provider, CDN and frozen player faults. It exercises
missing telemetry and measures restoration from the timing of the independent
synthetic probe. No live diagnosis or service-level result is inferred.
