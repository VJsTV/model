"""Rehearse the roster with independently reviewed identity and permission contracts."""

from dataclasses import replace
from datetime import timedelta
import json

from test_talent_roster import RosterTests
from vjstv.agency.roster import agency_access, production_identity


def run():
    from test_production_credits import ProductionTests
    from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope

    production = ProductionTests()
    production.setUp()
    fixture = RosterTests()
    fixture.setUp()
    policy = AgencyPolicy(clock=lambda: fixture.now)
    try:
        read_identity = production_identity(production.view)
        studio = read_identity("studio-b")
        member = read_identity("artist-aurora-b")
        assert studio.credits and member.credits == ()
        assert read_identity("unresolved-alias") is None
        request = fixture.request
        policy.provision_project(request.tenant_id, request.project_id, "brief-r1")
        policy.provision_member(request.tenant_id, request.project_id, request.principal, Role.MANAGER)
        policy.provision_member(request.tenant_id, request.project_id, fixture.client, Role.CLIENT)
        policy.admit_verified_subject(request.tenant_id, request.subject_id, "fixture-owner")
        fields = frozenset({Field.PORTFOLIO, Field.AVAILABILITY, Field.FIT, Field.FEES, Field.PREFERENCES})
        scope = Scope(request.tenant_id, request.project_id, request.subject_id, Purpose.MATCHING,
                      fields, fixture.now, fixture.now + timedelta(days=3))
        policy.consent("fixture-owner", scope)
        policy.delegate("fixture-owner", request.principal, scope)
        policy.provision_grant(request.principal, scope, Action.READ)
        client_scope = replace(scope, fields=frozenset({Field.FIT, Field.PORTFOLIO}))
        policy.provision_grant(fixture.client, client_scope, Action.READ)

        def context_for(asked, view):
            selected = fields if asked.principal == request.principal else client_scope.fields
            return policy.issue_context(
                asked.principal, asked.tenant_id, asked.project_id, asked.subject_id,
                Purpose.MATCHING, selected, fixture.now + timedelta(minutes=5), action=Action.READ,
            )

        fixture.roster._access = agency_access(policy, context_for)
        manager = fixture.view()
        client = fixture.view(replace(request, principal=fixture.client))
        assert {"fees", "preferences", "availability"} <= manager["fields"].keys()
        assert client["fields"].keys() == {"fit", "portfolio"}
        policy.revoke("fixture-owner", scope, delegate=request.principal)
        assert fixture.view() is None
        return {"schema_version": "1", "client_fields": sorted(client["fields"]),
                "studio_credit_count": len(studio.credits), "member_inherited_credit_count": len(member.credits),
                "manager_visible_after_revocation": False}
    finally:
        policy.close()
        fixture.doCleanups()
        production.doCleanups()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
