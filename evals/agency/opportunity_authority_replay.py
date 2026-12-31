"""Rehearse the opportunity consumer using the independently reviewed agency policy."""

from dataclasses import replace
from datetime import timedelta
import json

from .opportunity_replay import FIXTURE, load
from vjstv.agency.opportunities import MatchScope, RecordedSource, Watchlist, agency_authorizer


def replay():
    from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope

    now, tenant, sources, feeds = load(json.loads(FIXTURE.read_bytes()))
    notice = feeds["agency-intake"][0][0]
    project = notice.project_id
    actor, creator, owner = "fixture-manager", "fixture-artist", "fixture-owner"
    fields = frozenset({Field.BRIEF, Field.FIT})
    scope = Scope(tenant, project, creator, Purpose.MATCHING, fields, now, now + timedelta(hours=1))
    policy = AgencyPolicy(clock=lambda: now)
    contexts = {}
    watch = Watchlist(
        sources, admit=lambda source, ref: ref.reviewed, reviewer_allowed=lambda who, *_: who == "fixture-reviewer",
        matching_allowed=agency_authorizer(policy, lambda request, key: contexts.get(key)),
        opted_in=lambda request: request.creator_id == creator, clock=lambda: now,
    )
    try:
        policy.provision_project(tenant, project, "scope-r1")
        policy.provision_member(tenant, project, actor, Role.MANAGER)
        policy.admit_verified_subject(tenant, creator, owner)
        policy.consent(owner, scope)
        policy.delegate(owner, actor, scope)
        policy.provision_grant(actor, scope, Action.SHORTLIST)
        contexts[project] = policy.issue_context(
            actor, tenant, project, creator, Purpose.MATCHING, fields, now + timedelta(minutes=10),
            action=Action.SHORTLIST,
        )
        watch.refresh(tenant, notice.source_id, RecordedSource(((notice,),)))
        view = watch.inspect("fixture-reviewer", tenant, project)
        watch.approve("fixture-reviewer", tenant, project, view.revision, "fixture-proof", now + timedelta(hours=1))
        request = MatchScope(tenant, actor, creator, "FR", "individual", frozenset({"mapping"}))
        before = watch.matching(request)["opportunities"]
        assert len(before) == 1
        assert watch.matching(replace(request, tenant_id="other"))["opportunities"] == []
        policy.revoke(owner, scope, delegate=actor)
        after = watch.matching(request)["opportunities"]
        assert not after
        return {"schema_version": "1", "visible_before_revocation": len(before),
                "visible_after_revocation": len(after)}
    finally:
        watch.close()
        policy.close()


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
