"""Rehearse normalized intake and partnership scope on the owning pinned branches."""
from dataclasses import replace
from datetime import timedelta
import json

from test_brand_prospects import Fixture, NOW, SCOPE, brief, proof
from vjstv.agency.briefs import Document, extract
from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope as AgencyScope
from vjstv.contracts import Decision
from vjstv.partnerships.brand_adapters import agency_access, normalized_intake
from vjstv.partnerships.brands import Access, Intent, Scope


def run():
    candidate = brief()
    normalized = extract(candidate.id, (Document(proof("synthetic-inbound-source", private=True), """
Location: Paris, FR
Timezone: Europe/Paris
Dates: 2027-02-07..2027-02-10
Budget: EUR 1000-1500
"""),))
    candidate = replace(candidate, intake=replace(candidate.intake, source_revision=normalized.revision))
    policy = AgencyPolicy(clock=lambda: NOW)
    try:
        project, subject, owner = candidate.id, "synthetic-project-artist", "synthetic-owner"
        policy.provision_project(SCOPE.tenant, project, normalized.revision)
        policy.provision_member(SCOPE.tenant, project, SCOPE.principal, Role.MANAGER)
        policy.admit_verified_subject(SCOPE.tenant, subject, owner)
        fields = frozenset({Field.FIT, Field.BRIEF})
        consent = AgencyScope(SCOPE.tenant, project, subject, Purpose.PARTNERSHIP, fields,
                              NOW, NOW + timedelta(days=30))
        policy.consent(owner, consent)
        policy.delegate(owner, SCOPE.principal, consent)
        policy.provision_grant(SCOPE.principal, consent, Action.READ)
        access = agency_access(policy, lambda scope, _: policy.issue_context(
            scope.principal, scope.tenant, project, subject, Purpose.PARTNERSHIP, fields,
            NOW + timedelta(minutes=5), action=Action.READ,
        ), lambda *_: (project, subject))
        assert access(SCOPE, Access.CAMPAIGN) is Decision.ALLOW
        wrong_subject = agency_access(policy, lambda *_: policy.issue_context(
            SCOPE.principal, SCOPE.tenant, project, subject, Purpose.PARTNERSHIP, fields,
            NOW + timedelta(minutes=5), action=Action.READ,
        ), lambda *_: (project, "other-artist"))
        assert wrong_subject(SCOPE, Access.CAMPAIGN) is Decision.DENY
        verify = normalized_intake(lambda *_: normalized, lambda *_: True, lambda currency: {"EUR": 2}.get(currency))
        assert verify(SCOPE, candidate)
        assert not verify(SCOPE, replace(candidate, budget_minor=900_000))
        assert not normalized_intake(lambda *_: normalized, lambda *_: False, lambda _: 2)(SCOPE, candidate)
        fixture = Fixture()
        fixture.catalogue = replace(fixture.catalogue, campaigns=(candidate,))
        fixture.prospects.authorize = access
        fixture.prospects.verified_intake = verify
        assert fixture.rows()[0]["intent"] == Intent.INBOUND
        assert fixture.prospects.campaign(SCOPE, candidate.id, 1)[0].budget_minor == 123_400
        policy.revoke(owner, consent, delegate=SCOPE.principal)
        assert not fixture.prospects.permitted(SCOPE, Access.CAMPAIGN)
        assert not fixture.prospects.permitted(Scope("unrelated", SCOPE.principal), Access.CAMPAIGN)
        return {"normalized_inbound_verified": True, "unauthenticated_origin_denied": True,
                "budget_outside_normalized_range_denied": True, "wrong_subject_denied": True,
                "campaign_access_after_mandate_withdrawal": False}
    finally:
        policy.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
