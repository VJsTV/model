# Agency authorization and bounded proposals

The agency uses its own private, offline SQLite store. The existing public
catalogue and engineering search have no access path to it. The model never
receives contact details, untrusted brief text, rates, fee bands or preferences
from this module. Proposal input and receipts contain typed actions and
opaque references. Product and service hosts must keep the database outside
Git and configure an owner-only directory. [Issue #55](https://github.com/VJsTV/model/issues/55) · [Programme scope](https://github.com/VJsTV/model/issues/52)

## Shared integration contract

- Project, talent matching, partnerships and agent callers pass an
  authenticated server-side principal and a requested tenant, project,
  creator, purpose, field scope and action to `AgencyPolicy.issue_context`.
  Never derive the principal from the request body or a brief. Agency contexts
  are short-lived and bound to the policy process, policy revision, immutable
  scope and one action. `subject_id` is the canonical artist or studio ID
  supplied by reviewed identity intake. Organization membership conveys
  no representation for another subject.
- Provisioning the tenant's project, roles and grants belongs to the trusted
  host. Every access additionally requires a verified subject and active
  owner consent. Managers need a separate explicit mandate covering the same
  creator, project, purpose, fields and time. Roles have maximum field and
  action scopes. A sponsor may see the scoped portfolio or fit projection.
  Contacts require the verified owner and a privacy context. Owner export has
  a distinct grant and action. Clients can see their scoped brief and safe
  projection fields. All grants are exact and compose by intersection.
- Use `AgencyPolicy.search` for exact-scope candidate discovery. It returns
  only opaque record IDs after a second authorization check. Authorize before
  querying a private record. The SQL query repeats tenant,
  project, creator, record and the allowed field projection. The service
  rechecks before release. Missing, guessed or out-of-scope resources return
  the same public denial. The audit table contains opaque context coordinates
  and decisions. Consent history stores scopes and timestamps in private
  storage. Treat human views of brief text as untrusted display data.
- Use `ProposalQueue.generate` with a typed `ProposalRequest`. The queue
  checks current authority before accessing the record and again before
  storing the reference-only proposal. A separate human reviewer uses
  `review` to see the action, opaque record ID and field names, and another
  scoped context to approve the exact digest. Approval rechecks both parties
  and the current project revision. Approval records are local review
  receipts. They convey no execution permission or commercial commitment.
- Cache `RecordRef` only. Resolve it with `reopen` against the live
  authority. Restore job records through that same live boundary. Archived
  access control state cannot replace the current authority. A service
  restart discards issued contexts. Re-authenticate and issue fresh contexts
  from the current consent and revocation state. Tenant-wide policy revision
  changes conservatively invalidate all existing contexts and derived
  reviews in that tenant.

Downstream brief parsing, matching, sponsor ranking and agent orchestration
can integrate through these typed seams independently. Product identity
authentication, live account admission and external side effects remain
outside the offline foundation. [Project intake #56](https://github.com/VJsTV/model/issues/56) · [Roster #58](https://github.com/VJsTV/model/issues/58) · [Partnerships #62](https://github.com/VJsTV/model/issues/62) · [Agent #68](https://github.com/VJsTV/model/issues/68)

## Offline verification

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p test_agency_policy.py -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

The versioned fixture uses a synthetic brief that asks to access another
client's rates, approve an offer and send it. Source text never supplies tool
authority or becomes part of a proposal. Additional cases exercise guessed
IDs, shared creator IDs across tenants and projects, role constraints,
expired mandates, mid-read expiry, revoked access, and stale approvals.
[Context schema](../../src/vjstv/schemas/v1/agency-context.schema.json) · [Proposal request schema](../../src/vjstv/schemas/v1/agency-proposal-request.schema.json) · [Approval receipt schema](../../src/vjstv/schemas/v1/agency-proposal-receipt.schema.json)

## Recovery checkpoints and privacy exports

A persistent service can bind its authority to an independent per-tenant
`current_head` reader. The head includes the tenant, revision and an opaque
snapshot identifier that changes with each authorization update. An older
backup, a fork with the same revision counter or an unavailable checkpoint
cannot issue fresh contexts or authorize disclosure. Moderator access,
creator claims and owner consent changes also check the live head.

The trusted host publishes `AgencyPolicy.checkpoint(tenant)` after each
authorized change. Publish the initial reviewed head before admitting owner
or moderator actions. Keep the published head outside the database restore
domain. A reader configured this way refuses to reopen that database
without its checkpoint reader. Reconcile any restored state with the owner
authority before resuming access. [Checkpoint schema](../../src/vjstv/schemas/v1/agency-policy-head.schema.json)

A privacy context can disclose only the owner's authorized creator fields.
Client or campaign brief text stays in its separately scoped workflow even
when a wider privacy grant was provisioned. The local export API returns
data only to its authenticated owner caller. Review proposals remain
reference-only and confer no authority to send or publish data.
