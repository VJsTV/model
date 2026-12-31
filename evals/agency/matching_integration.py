"""Rehearse the matching adapters against the owning pinned dependency fixtures."""

import argparse
from dataclasses import replace
from datetime import timedelta
import json

from vjstv.agency.matching import Authority, Basis, Description, Feature, Gate, GateDecision, Matcher, Mode, PairReview, Quote, Scope
from vjstv.agency.matching_adapters import agency_pair_access, artist_from_card, calendar_gate, local_encoder, project_from_brief
from vjstv.agency.team_matching import TeamMatcher, calendar_team_review
from vjstv.contracts import Decision, EvidenceRef, Visibility


def proof(key):
    return EvidenceRef(key, "fixture-r1", "fixture/matching-integration", Visibility.PUBLIC, True)


def departments():
    from test_agency_briefs import AgencyBriefTests
    from test_rights_policy import RightsPolicyTests
    from test_talent_calendar import CalendarFixture
    from test_talent_roster import RosterTests, proof as roster_proof
    from vjstv.agency.briefs import Document, Field as BriefField
    from vjstv.agency.calendar import Phase, Resource, ResourceKind, agency_calendar_access, plan_from_brief
    from vjstv.agency.opportunities import (
        Category, MatchScope, Notice, NoticeState, RecordedSource, Source, SourceKind, Watchlist, agency_authorizer,
    )
    from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope as AgencyScope
    from vjstv.agency.roster import agency_access
    from vjstv.rights import ConsentAction, ConsentEvent

    briefs = AgencyBriefTests()
    briefs.setUp()
    f = RosterTests()
    f.setUp()
    r = RightsPolicyTests()
    r.setUp()
    calendar = CalendarFixture()
    now = f.now
    ledger = calendar.ledger()
    policy = AgencyPolicy(clock=lambda: now)
    actor, tenant, creator = f.manager, f.tenant, f.artist
    source = Source(tenant, "festival-readonly", SourceKind.FESTIVAL_FEED, proof("source"), now + timedelta(days=7), 2)
    notice = Notice(
        source.source_id, "opening", 1, now, "synthetic-festival", "2027", "visuals",
        "Synthetic mapping festival", NoticeState.OPEN,
        Document(proof("festival-brief"), briefs.briefs["festival-projection"]),
        Category.FESTIVAL,
    )
    fields = frozenset({Field.FIT, Field.BRIEF, Field.PORTFOLIO, Field.AVAILABILITY, Field.PREFERENCES, Field.FEES})

    def context(action):
        return policy.issue_context(
            actor, tenant, notice.project_id, creator, Purpose.MATCHING, fields, now + timedelta(minutes=5), action=action,
        )

    watch = Watchlist(
        (source,), admit=lambda *_: True, reviewer_allowed=lambda principal, *_: principal == "reviewer",
        matching_allowed=agency_authorizer(policy, lambda *_: context(Action.SHORTLIST)),
        opted_in=lambda scope: scope.creator_id == creator, clock=lambda: now,
    )
    try:
        watch.refresh(tenant, source.source_id, RecordedSource(((notice,),)))
        reviewed = watch.inspect("reviewer", tenant, notice.project_id)
        watch.approve("reviewer", tenant, notice.project_id, reviewed.revision, "fixture-review", now + timedelta(days=3))
        policy.provision_project(tenant, notice.project_id, reviewed.brief.revision)
        policy.provision_member(tenant, notice.project_id, actor, Role.MANAGER)
        policy.admit_verified_subject(tenant, creator, "owner")
        consent = AgencyScope(tenant, notice.project_id, creator, Purpose.MATCHING, fields, now,
                              now + timedelta(days=100))
        policy.consent("owner", consent)
        policy.delegate("owner", actor, consent)
        policy.provision_grant(actor, consent, Action.READ)
        policy.provision_grant(actor, consent, Action.SHORTLIST)
        watch_scope = MatchScope(tenant, actor, creator, "FR", "individual", frozenset({"mapping"}))
        assert len(watch.matching(watch_scope)["opportunities"]) == 1

        f.roster._access = agency_access(policy, lambda *_: context(Action.READ))
        brief = reviewed.brief
        performer = Resource(ResourceKind.PERSON, creator)
        demand = calendar.plan(resources=(performer,)).demands
        plan = plan_from_brief(tenant, "integration", brief, {phase: timedelta(minutes=45) for phase in Phase},
                               demand, "festival-venue")
        calendar.revision = brief.revision
        ledger._authorize = agency_calendar_access(policy, lambda *args: context(Action.READ), lambda *_: False)
        ledger.publish(calendar.calendar(performer, available=(plan.work,)))
        current_profile = replace(
            f.profile, revision="profile-integrated", opt_in_until=now + timedelta(days=100),
            mandates=tuple(replace(item, expires_at=now + timedelta(days=100)) for item in f.profile.mandates),
        )
        f.register.record(current_profile, expected=f.profile.revision)
        request = replace(f.request, project_id=notice.project_id, country="FR",
                          starts_at=plan.work.start, ends_at=plan.work.end, brand_category=None)
        card = f.view(request)
        def resolve(key, revision):
            item = roster_proof(key)
            return item if item.source_revision == revision else None

        artist = artist_from_card(
            tenant, card, resolve, group="fixture-group", proof=(proof("artist-profile"),),
            styles=(Feature("projection", Basis.DECLARED, proof("artist-style")),),
            description=Description("projection mapping geometric motion", (proof("artist-text"),)),
        )
        project = project_from_brief(
            tenant, brief, kind="festival", proof=(proof("project-approved"),),
            styles=(Feature("projection", Basis.DECLARED, proof("project-style")),),
            requirements=lambda _: (frozenset({"mapping"}), frozenset()),
            quote_currency="EUR", minor_unit_exponent=2, budget_minor=300_000, fixed_cost_minor=25_000,
            description=Description("festival facade projection", (proof("project-text"),)),
        )
        use_in_territory = replace(r.use, territory=project.territory)
        rights = replace(r.snapshot, terms=tuple(replace(
            term, starts_at=now - timedelta(days=1), expires_at=now + timedelta(days=90),
            territories=frozenset({project.territory}),
        ) for term in r.snapshot.terms))
        r.set_snapshot(rights)

        def review(scope, proj, candidate, role):
            cleared = r.engine.decide(use_in_territory, now).result
            available = calendar_gate(ledger, scope.principal, plan, (proof("calendar"),))
            active = any(
                row["project_id"] == proj.pin.record_id and row["brief"]["revision"] == proj.pin.revision
                for row in watch.matching(watch_scope)["opportunities"]
            )
            controls = tuple(
                available if gate is Gate.AVAILABILITY else GateDecision(
                    gate, cleared if gate is Gate.RIGHTS else (
                        Decision.ALLOW if gate is not Gate.OPPORTUNITY or active else Decision.DENY
                    ), (proof(gate.value),),
                )
                for gate in Gate
            )
            return PairReview(proj.pin, candidate.pin, role.seat_id, controls,
                              Quote("EUR", 50_000, 10_000, 0, (proof("quote"),)), frozenset({creator}))

        engine = Matcher(Authority(
            agency_pair_access(policy, lambda *_: context(Action.SHORTLIST)),
            lambda scope, ref: ref.reviewed, review,
        ))
        scope = Scope(tenant, actor)
        assert len(engine.match_projects(scope, artist, (project,))["recommendations"]) == 1
        assert len(engine.shortlist_artists(scope, project, "vj-1", (artist,))["recommendations"]) == 1
        teams = TeamMatcher(engine, review_team=calendar_team_review(
            ledger, lambda *_: plan, lambda *_: (proof("combined-calendar"),),
        )).staff_project(scope, project, (artist,))
        assert teams["teams"] and not teams["teams"][0]["complete"]
        assert len(teams["teams"][0]["assignments"]) == 1
        use = r.holders[next(iter(r.holders))]
        withdrew = ConsentEvent(use, 1, ConsentAction.WITHDRAW, now, "owner", (proof("withdrawal"),))
        r.set_snapshot(replace(rights, generation=2, consent=(withdrew,)))
        assert engine.shortlist_artists(scope, project, "vj-1", (artist,))["recommendations"] == []
        policy.revoke("owner", consent, delegate=actor)
        assert engine.match_projects(scope, artist, (project,))["recommendations"] == []
        return {"authorized_watchlist_projects": 1, "approved_brief_phases": len(plan.blocks),
                "eligible_directions": 2, "calendar_checked_partial_assignments": 1,
                "visible_after_rights_withdrawal": 0}
    finally:
        watch.close()
        ledger.close()
        policy.close()
        f.doCleanups()


def embedding():
    from vjstv.embeddings import FixtureEncoder, Input, Modality, Space
    from vjstv.timed_media import ModelPin

    from .matching_replay import FIXTURE, SCOPE, load

    fixture = json.loads(FIXTURE.read_bytes())
    artists, projects, authority = load(fixture)
    raw = fixture["artists"] + fixture["projects"]
    space = Space("synthetic-styles", ModelPin("fixture-local", "a" * 64, proof("model-license")),
                  "b" * 64, len(fixture["semantic_axes"]), (Modality.TEXT,))
    encoder = FixtureEncoder(space, {
        (Modality.TEXT, Input(Modality.TEXT, row["text"]).digest): row["local_vector"] for row in raw
    })
    admitted = True

    def allowed(scope, candidate):
        return admitted and scope == SCOPE and candidate == space

    engine = Matcher(authority, semantic=local_encoder(encoder, allowed))
    report = engine.shortlist_artists(SCOPE, projects["facade"], "visual", artists.values(), mode=Mode.LOCAL_EMBEDDING)
    assert report["recommendations"]
    assert any(reason["rule_revision"] == space.fingerprint for row in report["recommendations"]
               for reason in row["reasons"])
    admitted = False
    disabled = engine.shortlist_artists(SCOPE, projects["facade"], "visual", artists.values(), mode=Mode.LOCAL_EMBEDDING)
    assert all(reason["signal"] != "local_embedding_similarity" for row in disabled["recommendations"]
               for reason in row["reasons"])
    return {"fixture_encoder_space": space.fingerprint, "fallback_after_model_revocation": "rules"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--embedding", action="store_true", help="Exercise the pinned local FixtureEncoder interface")
    args = parser.parse_args()
    print(json.dumps(embedding() if args.embedding else departments(), indent=2))
