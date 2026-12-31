# Creator onboarding and privacy workflows

An invitation binds an authenticated private account to a tenant, a
canonical artist or studio ID and its creator kind. A claim refers to
evidence held in the owner's private review system. The model stores opaque
references, so an account, shared studio inbox or public portfolio supplies
no authority by itself. Artist representation and studio representation use
separate subject scopes even when the same account owns both. The public
editorial and catalogue indexes keep their own reviewed projections.
[Issue #38](https://github.com/VJsTV/model/issues/38) · [Agency authorization](authorization.md)

## Onboarding and disputed ownership

1. A trusted host enrolls an invited subject and appoints tenant moderators.
2. The invited claimant submits an opaque evidence reference. A moderator
   assesses that evidence independently. A second moderator adjudicates
   supported claims after competing pending claims have been assessed.
3. A supported competing claim freezes current agency access until the
   dispute is resolved. Merely submitting a competing claim leaves existing
   authority intact. A claimant can appeal a rejected claim with new
   evidence. Review decisions retain reviewer and evidence references in
   the private moderation log.
4. Adjudication records the verified owner. Transfer archives the previous
   private records outside normal retrieval and clears previous consent,
   mandates and grants. An owner may then separately opt in to a project
   or delegate a manager within a defined scope. Reinstatement after
   withdrawal requires fresh evidence and grants.

## Consent, correction, export and withdrawal

- Subject owners can grant or withdraw project-purpose consent and delegate
  or revoke a manager. The authorization log retains scope and timing.
- A verified owner submits a correction to one field on an authorized
  private record. Independent moderators use both a tenant appointment
  and a current project review or approval context. A reviewer's human
  view can see the exact current and proposed values. Final decisions
  contain only opaque references. Acceptance invalidates old projections.
  Contact corrections remain in the owner's restricted data steward
  workflow.
- Owner exports use a dedicated privacy-purpose context, explicit field
  grant and current consent. The interface returns only the authorized
  local projection. Account recovery and exceptional regulatory requests
  require the owner-controlled privacy process.
- Global subject withdrawal closes existing claims, removes agency
  authority and invalidates outstanding contexts immediately. Pending
  corrections and proposals cannot then be approved. Retained private
  records remain under restricted custody. Retention and deletion
  schedules belong to deployment's reviewed data policy.

The authority intentionally discards contexts on restart and invalidates
them on tenant policy changes. Correction review is time-bounded to the
author's original context. Requests that expire or lose authority must
be resubmitted under a fresh context. The offline implementation does
not verify real identity documents, notify anyone, publish a profile or
execute commercial actions. [Creator claim schema](../../src/vjstv/schemas/v1/agency-creator-claim.schema.json) · [Agency policy issue](https://github.com/VJsTV/model/issues/55)

## Offline verification

```sh
PYTHONPATH=src python3.12 -m unittest discover -s tests -p 'test_agency*.py' -v
make check PYTHON=python3.12
make demo PYTHON=python3.12
```

[Versioned governance fixture](../../tests/fixtures/agency/creator-claims.v1.json)
