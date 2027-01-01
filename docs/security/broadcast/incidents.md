# Broadcast security incident response

`classify_event` turns closed event categories into stable severity, accountable
role and response codes. The returned report contains no excerpts, credential IDs,
hostnames, manifests, signatures or addresses. Keep detailed evidence in the owner's
restricted incident store under an opaque case ID.

| Event | Decision and response |
| --- | --- |
| Invalid signature or denied release | Hold the candidate. Confirm the trusted signer, immutable artifacts and current grant through the release owner |
| Replayed release | Hold. Reconcile the independent revision checkpoint before allowing another stage |
| Revoked credential | Stop accepting the identity. Follow the custodian's revocation and replacement process |
| Unauthorized host operation | Reject the operation. Review the principal's authenticated scopes and supervisor boundary |
| Mismatched deployment | Withhold verification and assess the previous independently confirmed release for rollback |
| Missing verifier, binding or observation | Hold the candidate. Obtain independent, current evidence or leave escalation with the owner |
| Frozen or unavailable playback | Keep viewer-facing status unverified. Ask the owner to assess recovery and independently confirm progressing frames |

During triage record detection time, severity, affected channel aliases, protected
evidence references, current policy revision and the response owner. During
containment record which current approvals were withdrawn and which transitions
remain blocked. A fresh scheduler heartbeat establishes telemetry freshness.
Only a separately authorized playback observation establishes advancing output.
If the accountable operator is unavailable, retain the approved state and escalate
through the owner's incident process.

For recovery, first verify the target artifact and current rights, then require
independent installation and playback receipts for the new release revision.
Record detection-to-restoration time only once playable output is independently
observed. Preserve a redacted decision history with disposition, residual risk and
postmortem owner. [Credential response](../credential-response/README.md) · [Issue #35](https://github.com/VJsTV/model/issues/35)

Use the release gate's current-verification read for owner-side checks of an
already verified revision. It compares stored signed bytes with the ledger
identity, checks the current approval and signature, and asks the independent
evidence authority about the exact installation and playback receipts.
Stale playback, withdrawn evidence or an incomplete restore leaves current
verification unavailable. A verified historical revision remains available
for the restricted incident record. This check grants no host action or
credential access.
