# Explicit production credits and public profiles

The [v1 production manifest](../../src/vjstv/schemas/v1/production-credits.schema.json) pins its identity snapshot
and records work, performance and project targets. Credits refer to exactly one target and an explicit subject and
role. Roles distinguish VJ, visual artist, creative director, developer, projection mapping specialist, audiovisual
technician, filmmaker, production crew and studio production. A performance may refer to a work. The link never
turns the work’s credits into performance credits. Production partners are explicit organization references.

Affiliations such as membership, collaboration and client relationships have separate claims and time windows.
A former member can still have an explicit credit for work they performed. Membership, client work, or a studio’s
participation supplies no individual credit. Client edges stay outside public profiles. Use
`studio_claims` to stage studio type, equipment, portfolio links and unresolved project labels as review suggestions.
No title match creates a project edge. [Studio issue #21](https://github.com/VJsTV/model/issues/21)

Every claim records a source revision, reviewed state, time bounds and, for production edges, a confidence score.
Credit time bounds apply at the production date when recorded. Authorization and evidence are checked at projection time.
An admitted disputed or withdrawn credit suppresses that role on that exact target for the canonical subject, even
when another source repeats the claim. The restriction callback authorizes the protective decision separately from
whether the dispute can be published. Disputed affiliations are similarly withheld. Candidate scores and reviewed
claim confidence are ordinal signals. They are separate from booking authority or identity authorization.

## Integration handoff

- **Catalogue graph.** Use `ProductionView.credits_for_target(kind, stable_id)` after resolving an admitted target.
  Preserve `claim_id`, `source_subject_id`, and `evidence` in the graph even when delivering a current canonical ID.
  `CreditEdge.attribution_fields()` provides the subject, role and evidence fields for `media.Attribution` in #96.
  When a reviewed split reverses an earlier merge, the original edge becomes independently resolvable again.
- **Talent roster.** Resolve approved practitioner IDs through `IdentityView.practitioner`, then use
  `ProductionView.credits_for_practitioner`. Treat unresolved or ambiguous names as review cases. Roster availability,
  delegation, opt-in and contact scopes remain under the talent authority. [Talent roster issue #58](https://github.com/VJsTV/model/issues/58)
- **Public catalogue.** Construct an explicit public `IdentityAccess` and `ProductionAccess` before exposing
  `public_profile`. Its [v1 projection](../../src/vjstv/schemas/v1/creative-public-profile.schema.json) includes a
  reviewed professional or stage name, admitted aliases and profile facts, explicit credits and permitted dated
  affiliations. A caller supplies the target, affiliation, credit and restrictive-decision policies. Withdrawn
  evidence and hidden endpoints stay outside output. The public view carries evidence revisions and claim IDs.

Production references, external identities and reviewer approvals in these examples are synthetic. Private domains
and real source records require separately authorized import and evidence review. [Identity contracts](creative-identity.md)

```sh
PYTHONPATH=src python -m unittest discover -s tests -p test_production_credits.py -v
```
