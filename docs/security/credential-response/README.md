# Owner-controlled credential response

Keep the inventory and attestations in the owner's restricted incident store.
A credential record uses an assigned inventory ID, principal alias, accountable
custodian, system zone, class, issuance, expiry and lifecycle state. Use aliases
created for the register. The contract has no field for a credential value,
credential location, personal details, URL, excerpt, or transport response.
`CredentialMetadata.parse` rejects unexpected fields. `CredentialInventory.summary`
exports counts by class and state. [Credential metadata schema](credential-metadata.v1.schema.json)

| Status | Evidence required |
| --- | --- |
| Unverified | Assigned at intake. A redacted line, removed text or replacement alone leaves revocation unverified |
| Rotated | Current inventory marks the old credential revoked and the replacement active for the same scope. The custodian supplies authenticated evidence for both actions |
| Cleared | An approved reviewer other than the custodian verifies the installed configuration and attests that residual copies are contained. The known exposure window closes by verified revocation |

## Procedure

1. Record the credential class, custodian, affected system and best-known exposure
   window privately. Record uncertainty as unknown. Graphs, traces, logs, quoted
   excerpts and public issue updates carry a generic event or aggregate count.
2. The owner contains the affected operation and records the provider's revocation
   evidence for the old credential. The owner provisions the replacement in the
   approved secret store and records the expected scope and activation evidence.
3. An approved reviewer checks the current installed configuration out of band
   and reviews residual copies in relevant logs, artifacts and backups. Sign-off
   binds the two credential IDs, each evidence type, actor and observation time.
   Verify the owner's evidence and the independent review before clearing.
4. Review historical cleanup with the owner after containment. Record any
   remaining copies or unknown exposure as open. The public runbook supports
   broadcast, deployment, GitHub, mail and billing credential classes.

Store `RotationRecord.to_wire()` output using the [v1 rotation record schema](rotation-record.v1.schema.json).
Use a current inventory and an owner-supplied `verify_attestation` implementation
that binds the complete typed attestation to a trusted record. The examples use
synthetic receipts. Live clearance requires the owner's provider evidence and an
independent installed-configuration check. [Issue #4](https://github.com/VJsTV/model/issues/4)
