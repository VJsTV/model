# Broadcast isolation and machine access proposal

The pinned product inventory records source intent for repository sync,
scheduling, restarts, encoder delivery, and heartbeat status. It cannot establish
what is installed or serving on a broadcast host. Keep installation and playback
verification with the independent owner-appointed observers. [Pinned product inventory review](https://github.com/VJsTV/model/pull/74) · [Issue #5](https://github.com/VJsTV/model/issues/5) · [Issue #32](https://github.com/VJsTV/model/issues/32)

| Principal → receiving boundary | Allowed operation | Writable state and containment | Owner |
| --- | --- | --- | --- |
| Model → release approval | Submit a review proposal | Draft queue | Model maintainer |
| Builder → distribution | Submit an immutable candidate artifact | Candidate namespace | Build owner |
| Release approval → gate | Supply a signed release and current scoped approval evidence | Approval records | Release custodian |
| Host supervisor → distribution | Read an approved immutable artifact | Local read-only staged copy | Broadcast host owner |
| Scheduler → host supervisor | Request a channel apply | Channel-scoped request record | Broadcast owner |
| Scheduler → website | Report scheduler status | Telemetry for the assigned channel | Product owner |
| Host supervisor → release gate | Stage a verified candidate or request one-time activation with a separate action grant | Channel release ledger | Broadcast host owner |
| Installation observer → release gate | Attest the specific installed digests | Independent installation evidence | Deployment reviewer |
| Playback observer → release gate | Attest progressing output for that release | Independent playback evidence | Playback reviewer |
| Owner console → release gate | Stage a signed, higher-revision rollback request | Channel release ledger | Broadcast owner |
| Encoder → provider | Deliver one approved channel | Channel ingest outside the control plane | Broadcast owner |
| Media worker → local job storage | Produce bounded derivatives from read-only approved media | Private job output only | Media processing owner |

Use an owner-managed authenticated transport, such as mTLS with a private trust
root and short-lived, audience-bound workload claims. The receiver constructs
`AuthenticatedPeer` after validation. `MachinePolicy` checks an active credential,
principal, audience, freshness, fixed source-to-destination action and exact
per-channel scope. A compromised identity can exercise only its assigned operations
while its credential remains active. Administrative commands and container
management require separate owner authority. The model, website, scheduler and
media worker receive no host administration grant.

The approved host supervisor is installed and managed by the host owner.
Promotion requires immutable approved artifacts, current rights and an independent
release gate. Source synchronization is confined to the build/distribution boundary.
The encoder mounts approved media read-only, runs non-root with resource limits,
and has only channel ingest credentials and provider egress. Media processing uses
a separate isolation domain, read-only authorized inputs, bounded private output
and no egress or live credential. Use fixed, reviewed processing recipes. A
completed media artifact requires independent checksum and rights review before
entering distribution. `isolation_violations` checks these proposed workload
profiles in synthetic tests. Installed enforcement is an owner verification step.

Prioritize restricting administration to the owner, separating source/build from
host activation, removing control authority from processing workloads, and
independently confirming release and player behavior. Missing permissions,
unavailable verification, stale telemetry and unreadable artifacts leave a
candidate on hold. [Incident response](../../security/broadcast/incidents.md)
