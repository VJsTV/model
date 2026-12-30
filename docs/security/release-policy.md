# Offline broadcast release policy

## Audit of the initial policy

The v1 `ReleaseManifest` binds channel, revision, immutable image and playlist
SHA-256 digests, the rights grant revision, designated signer and expiry. Its
`authorize_release` helper verifies one request using caller-supplied policy and
revision state. The original fixture verifier checks deterministic test bytes.
This helper remains available with the same v1 encoding. It has no deployment
ledger, workload authorization, or independent observation interface.
[Initial release policy review](https://github.com/VJsTV/model/pull/49)

## Versioned gate

Use `ReleaseManifestV2.parse` for the [v2 wire format](release-manifest.v2.schema.json).
It accepts canonical UTF-8 compact JSON with sorted object keys, a fixed v2
schema tag, UTC timestamps with six fractional digits, and a one-hour maximum
manifest lifetime. The signed payload binds a channel and host group to a
monotonic revision, trust epoch, exact artifact pair, rights revision, signer
credential ID and optional rollback references. The parser enforces time and rollback
ordering. The verifier uses the digest of the exact signed bytes for later receipts.

`OpenSSLEd25519Verifier` integrates an owner-selected local OpenSSL 3 executable and
its reviewed Ed25519 provider. The operator supplies only trusted public keys by
credential ID. Verification runs with a bounded timeout, an absolute executable,
a closed environment and no shell. The published fixture consists of a synthetic
public key, a detached signature and the signed payload. The private key remains
outside the repository and outside the gate.

The host supplies authenticated peer claims, a trusted clock, current credential metadata and a
current owner-approved `ReleaseRules` snapshot. The rules bind the approved
artifact pair, rights revision, signer, target and epoch. The owner independently
reviews candidate artifacts and permission state before supplying this snapshot.
An untrusted machine request cannot supply the trusted policy or identity.
[Machine authentication and isolation](../broadcast/isolation/README.md)

| Transition | Required evidence |
| --- | --- |
| Stage | Authenticated host supervisor, current policy, exact approved artifact pair, valid signature and higher revision. An owner-scoped machine request is required for rollback staging |
| Authorize activation | Separate host activation scope, exact manifest digest, active stage and current signing and rights policy. The ledger consumes this authorization once |
| Verify | Authentic installation and playback witnesses, distinct from each other and the staging/activation actors. Both bind to the exact release, installation precedes the fresh player observation, and frames advance |
| Recover | Latest candidate failed or lost approval. Stage a newly signed higher revision for the most recent previously verified artifact pair still explicitly approved by current rules |

Install and playback evidence IDs are single-use across this ledger. A dated
installation mismatch or a verified frozen frame counter records a failure.
Missing, mismatched, replayed and stale receipts leave verification blocked.
A scheduler tick or scheduler acknowledgment carries no installation or playback
verification authority. Ledger receipts retain expected and observed artifact
hashes, timestamps, role identities and rollback lineage for owner review. The
owner's evidence store uses the [v1 ledger receipt schema](broadcast/release-evidence.v1.schema.json).

## Replay defense and recovery

Use a durable trust-owned ledger per host group and channel. SQLite serializes
staging and activation within that ledger. A revision stays consumed after
failure, expiry, process restart or epoch change. An epoch change cannot lower
the current revision floor. When an authenticated operator restores storage,
compare it with the independently retained checkpoint containing the last
revision, signed manifest digest and transition phase. This detects a backup at
the same revision that predates the confirmed activation authorization. Retain the
independent activation checkpoint before using that authorization at the host.
Reconcile restored state with the owner before allowing writes when the ledger
is behind or disagrees with the checkpoint. The fixture ledger does not provide
an independent storage authority on its own.

A rollback stages a new signed release and requires the same evidence as any
other rollout. A prior verification record is historical evidence. Current
artifact approval, authorization and rights must still permit the restore. Loss
of verification leaves the previous verification record intact and enters the
owner incident process. The model-side gate stores decisions and evidence only.
Installed authentication, distribution, supervisor enforcement and end-to-end
playback require separate owner verification. [Broadcast incident response](broadcast/incidents.md)

Run the synthetic policy and signature checks with Python 3.12 and OpenSSL 3.

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_broadcast_release.py -v
make check
make demo
```
