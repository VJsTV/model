"""Reproduce the local team-hold and authorization replay."""

from dataclasses import replace
from datetime import timedelta
import json

from test_talent_calendar import CalendarFixture
from vjstv.agency.calendar import Command, Intent, State


def run():
    fixture = CalendarFixture()
    calendar = fixture.ledger()
    try:
        for resource in fixture.resources:
            calendar.publish(fixture.calendar(resource))
        plan = fixture.plan()
        command = fixture.hold(plan)
        hold = calendar.apply(command)
        competing = fixture.plan("competing", resources=(fixture.crew, fixture.projector))
        collision = calendar.availability("manager", competing)
        approvals = fixture.approvals(calendar, plan)
        released = calendar.apply(Command("incomplete", "manager", Intent.CONFIRM, plan, hold.version,
                                          approvals=approvals[:1]))
        available = calendar.availability("manager", competing)
        next_plan = replace(plan, bundle_id="revised-attempt")
        next_hold = calendar.apply(fixture.hold(next_plan))
        confirmed = calendar.apply(Command("accepted", "manager", Intent.CONFIRM, next_plan,
                                           next_hold.version, approvals=fixture.approvals(calendar, next_plan)))
        assert hold.state is State.HELD and released.state is State.RELEASED and confirmed.state is State.CONFIRMED
        return {
            "schema_version": "1", "hold": hold.to_wire(), "competing_equipment_hold": collision.value,
            "incomplete_team": released.to_wire(), "availability_after_release": available.value,
            "confirmed": confirmed.to_wire(),
        }
    finally:
        calendar.close()


def run_authority():
    """Exercise Sessions 19 and 22 with their pinned synthetic contracts."""
    from test_agency_briefs import AgencyBriefTests, document
    from vjstv.agency.briefs import extract
    from vjstv.agency.calendar import Phase, ResourceKind, agency_calendar_access, plan_from_brief
    from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope

    brief_fixture = AgencyBriefTests()
    brief_fixture.setUp()
    f = CalendarFixture()
    ledger = f.ledger()
    policy = AgencyPolicy(clock=lambda: f.now)
    try:
        brief = extract(f.project, (document(brief_fixture.briefs["festival-projection"]),))
        f.revision = brief.revision
        plan = plan_from_brief(
            f.tenant, "brief-bundle", brief, {phase: timedelta(minutes=45) for phase in Phase},
            f.plan().demands, "festival-fixture-venue",
        )
        policy.provision_project(f.tenant, f.project, brief.revision)
        policy.provision_member(f.tenant, f.project, "manager", Role.MANAGER)
        fields = frozenset({Field.AVAILABILITY})
        for demand in plan.demands:
            if demand.resource.kind is ResourceKind.PERSON:
                person = demand.resource.resource_id
                owner = f"owner-{person}"
                policy.admit_verified_subject(f.tenant, person, owner)
                scope = Scope(f.tenant, f.project, person, Purpose.MATCHING, fields, f.now,
                              f.now + timedelta(days=80))
                policy.consent(owner, scope)
                policy.delegate(owner, "manager", scope)
                for action in (Action.READ, Action.DRAFT):
                    policy.provision_grant("manager", scope, action)
            ledger.publish(f.calendar(
                demand.resource, available=(f.calendar(demand.resource).available[0],
                                            plan.work),
            ))
        def context_for(actor, actual, resource, action):
            return policy.issue_context(
                actor, actual.tenant_id, actual.project_id, resource.resource_id, Purpose.MATCHING,
                fields, f.now + timedelta(minutes=5), action=action,
            )

        ledger._authorize = agency_calendar_access(policy, context_for, lambda *_: True)
        started = ledger.apply(f.hold(plan))
        assert started.state is State.HELD
        approvals = f.approvals(ledger, plan)
        policy.revoke(owner, scope, delegate="manager")
        denied = ledger.apply(Command("revoked", "manager", Intent.CONFIRM, plan, started.version,
                                      approvals=approvals))
        assert denied.outcome == "access_unavailable"
        return {"schema_version": "1", "admitted_brief_phases": len(plan.blocks),
                "before_revocation": started.outcome, "after_revocation": denied.outcome}
    finally:
        policy.close()
        ledger.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authority-replay", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run_authority() if args.authority_replay else run(), indent=2))
