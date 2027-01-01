# Broadcast reliability qualification

This is an offline qualification of the model's schedule, release and
evidence contracts. It exercises synthetic plans, faults and receipts. No
provider probe, credential operation, host command or production change is
needed to reproduce it.

| Issue | Verified locally | Remaining approval or evidence |
| --- | --- | --- |
| #4 | Owner attestation, independent clearance, residual copies and redacted inventory tests | Actual rotation, revocation and installed configuration belong to the owner |
| #5, #32 | Proposed role and host isolation, signed manifests, exact artifact scope, activation authorization, replay checkpoint and rollback tests | Installed supervisor and media-worker isolation, independent verification and operator availability |
| #7, #33 | Atomic signed desired playlist, current scoped rights, deterministic overrides, DST and midnight boundaries, and exact retry | Connection to the independently administered product control plane |
| #34, #53 | Original stale acknowledgment sequence, lease expiry, slot rollover, cross-channel rollback, duplicate delivery, fenced restart, bounded retry and revoked fallback | Review and merge the desired-state and recovery integration |
| #35 | Operation-bound independent picture, startup, freeze, buffering, route recovery, recording gaps and checksums, and layer-specific incident evidence | Real device and provider cohorts, independently measured detection and recovery, staffed incident review |
| #16, #36 | Versioned three-channel planning scenarios, shared-fault and last-mile-capacity limits, dated price inputs and generated-frame CPU measurements | Current commercial quotes, sustained target throughput, redundancy, glass-to-glass latency and owner approval |
| #15, #42, #43, #67 | Evidence contracts keep approval, commercial decisions, editorial eligibility, playback and release promotion separate | Separate independent promotion, editorial and commercial reviews remain required |

## Reproduce

```sh
make check PYTHON=python3.12
make check-schemas
make demo PYTHON=python3.12
PYTHONPATH=src python3.12 -m evals.broadcast.playback_qos
PYTHONPATH=src python3.12 -m evals.broadcast.diagnosis_rehearsal
PYTHONPATH=src python3.12 -m evals.broadcast.concurrent_capacity --encoders
```

Record an incident under the affected channel and revision. Keep the affected
time range, detection, reporter and route evidence with the independent
operator. Treat missing or contradictory evidence as unknown. Do not equate
unknown coverage with an outage or an uptime success. Restore only with proof
from a permitted independent player. Verify source and backup checksums
separately from recording continuity. Feed the confirmed timeline, owner and
remaining risk into the postmortem review.

Prefer a bounded, rights-cleared fallback proposal on an independent path.
When the route, entitlement or observation is unavailable, keep the state
unconfirmed and escalate through the owner. Capacity and pricing here support
scenario comparison. They do not authorize a migration or provide a live
service-level guarantee.
