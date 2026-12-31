"""Rehearse project workflow against pinned agency, matching, calendar and finance contracts."""
import json
from dataclasses import replace
from datetime import timedelta

from test_talent_calendar import CalendarFixture
from vjstv.agency.briefs import Document, extract
from vjstv.agency.calendar import ResourceKind, Window
from vjstv.agency.matching import (
    Artist, Authority, Basis, Feature, Gate, GateDecision, Matcher, PairReview, Pin, Project, Quote,
    Role as MatchingRole, Scope as MatchingScope,
)
from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope as AgencyScope
from vjstv.agency.project_adapters import (
    agency_project_access, availability_artifact, commercial_scenarios, current_inputs, qualified_brief,
    shortlist_artifact,
)
from vjstv.agency.project_proposals import ArtistShare, Deliverable, DeliverableFee, Fee, ProjectProposals, Proposal
from vjstv.agency.projects import Milestone, Operation, ProjectDenied, ProjectJournal, ProjectPlan, Scope, Step
from vjstv.agency.team_matching import TeamMatcher, calendar_team_review
from vjstv.contracts import Decision, EvidenceRef, Visibility


def proof(key, revision="synthetic-v1"):
    return EvidenceRef(key, revision, "fixtures/agency/project-workflow", Visibility.PRIVATE, True)


def run():
    fixture = CalendarFixture()
    scope = Scope(fixture.tenant, fixture.project)
    people = tuple(resource.resource_id for resource in (fixture.artist, fixture.crew))
    brief = extract(scope.project, (Document(proof("source"), """
Location: Paris, FR
Crew: mapping | electronics
Deliverables: mapping rehearsal, facade performance
Budget: EUR 4500
"""),))
    brief_pin = qualified_brief(scope, brief, proof("brief", brief.revision))
    fixture.revision = brief.revision
    calendar_plan = fixture.plan()
    ledger = fixture.ledger()
    policy = AgencyPolicy(clock=lambda: fixture.now)
    policy.provision_project(scope.tenant, scope.project, brief.revision)
    for actor, role in (("manager", Role.MANAGER), ("client", Role.CLIENT), ("reviewer", Role.REVIEWER),
                        *((artist, Role.ARTIST) for artist in people)):
        policy.provision_member(scope.tenant, scope.project, actor, role)
    scopes = {}
    for artist in people:
        policy.admit_verified_subject(scope.tenant, artist, artist)
        consent = AgencyScope(scope.tenant, scope.project, artist, Purpose.MATCHING,
                              frozenset({Field.BRIEF, Field.FEES, Field.FIT}),
                              fixture.now, fixture.now + timedelta(days=30))
        scopes[artist] = consent
        policy.consent(artist, consent)
        policy.delegate(artist, "manager", consent)
        for actor, actions in (
            ("manager", (Action.READ, Action.DRAFT, Action.SHORTLIST)),
            ("client", (Action.READ, Action.REVIEW)),
            ("reviewer", (Action.APPROVE,)),
            (artist, (Action.DRAFT,)),
        ):
            for action in actions:
                policy.provision_grant(actor, consent, action)

    def context(actor, subject, action, fields):
        return policy.issue_context(actor, scope.tenant, scope.project, subject, Purpose.MATCHING,
                                    fields, fixture.now + timedelta(minutes=5), action=action)

    def affected(actor):
        return (actor,) if actor in people else people

    access = agency_project_access(
        policy,
        lambda sc, actor, rev, step, action, fields: (
            context(actor, subject, action, fields) for subject in affected(actor)
        ),
        lambda sc, actor, rev, step: affected(actor),
        lambda sc: 1 if sc == scope else None,
        lambda sc, actor: {"manager": Role.MANAGER, "client": Role.CLIENT, "reviewer": Role.REVIEWER}.get(
            actor, Role.ARTIST if actor in people else None
        ),
    )
    journal = ProjectJournal(authorize=access, evidence_current=lambda _, actor, ref: ref.reviewed,
                             clock=lambda: fixture.now)

    sequence = 0

    def record(actor, step, **data):
        nonlocal sequence
        op = Operation(f"step-{sequence + 1}", sequence, 1, step, proof(f"record-{sequence + 1}"), **data)
        receipt = journal.append(scope, actor, op)
        sequence = receipt.sequence
        return receipt

    def can_match(sc, project, artist):
        ctx = context(sc.principal, artist.record_id, Action.SHORTLIST, frozenset({Field.FIT, Field.BRIEF}))
        return policy.authorize(sc.principal, ctx, Action.SHORTLIST).result is Decision.ALLOW

    def review(sc, project, artist, role):
        checks = tuple(GateDecision(gate, Decision.ALLOW, (proof(gate.value),)) for gate in Gate)
        return PairReview(project.pin, artist.pin, role.seat_id, checks,
                          Quote("EUR", 60_000, 4_000, 0, (proof("quote"),)), frozenset({artist.pin.record_id}))

    try:
        for resource in fixture.resources:
            ledger.publish(fixture.calendar(resource))
        record("manager", Step.LEAD)
        phase_ids = {block.phase: block.phase.value for block in calendar_plan.blocks}
        journal_plan = ProjectPlan(brief_pin, people, "client", "reviewer", tuple(
            Milestone(block.phase.value, block.phase.value, people[index % len(people)],
                      block.window.start, block.window.end, checks=("technical-review",))
            for index, block in enumerate(calendar_plan.blocks)
        ))
        record("manager", Step.QUALIFY, plan=journal_plan)
        project = Project(
            Pin(scope.tenant, scope.project, brief.revision, (brief_pin,)), "festival", "FR",
            tuple(MatchingRole(f"seat-{role}", role, frozenset(), frozenset(), (proof(f"role-{role}"),))
                  for role in ("mapping", "electronics")),
            (), None, "EUR", 450_000, 10_000,
        )
        candidates = tuple(
            Artist(Pin(scope.tenant, person, "fixture-artist", (proof(person),)), "synthetic",
                   (Feature(role, Basis.VERIFIED, proof(f"verified-{role}")),), (), (), (), None)
            for person, role in zip(people, ("mapping", "electronics"))
        )

        def team_plan(sc, project, rows):
            selected = {person for row in rows for person in row.people}
            return replace(calendar_plan, demands=tuple(
                demand for demand in calendar_plan.demands
                if demand.resource.kind is ResourceKind.EQUIPMENT or demand.resource.resource_id in selected
            ))

        matching = TeamMatcher(Matcher(Authority(can_match, lambda _, ref: ref.reviewed, review)),
                               review_team=calendar_team_review(ledger, team_plan, lambda *_: (proof("schedule"),)))

        def shortlist(state):
            return shortlist_artifact(state, matching, MatchingScope(scope.tenant, "manager"), project, candidates,
                                      lambda person: person)

        def availability(state, selected):
            return availability_artifact(state, ledger, "manager", calendar_plan, lambda person: (person,),
                                         phase_ids.get, selected)

        state = journal.read(scope, "manager")
        selected = shortlist(state)
        record("manager", Step.SHORTLIST, artifact=selected)
        available = availability(state, selected)
        record("manager", Step.AVAILABILITY, artifact=available, valid_until=fixture.now + timedelta(hours=2))
        labels = (Deliverable.INSTALLATION, Deliverable.REHEARSAL, Deliverable.PERFORMANCE, Deliverable.TEARDOWN)
        proposal = Proposal(
            scope, 1, brief.revision, selected, available, fixture.now.date(),
            tuple(DeliverableFee(milestone.id, label,
                                 Fee("EUR", 100_000, 5_000, 2_000, 1_000, 2_000,
                                     (ArtistShare(milestone.owner, 50_000, 1000),)))
                  for milestone, label in zip(journal_plan.milestones, labels)),
            (), proof("price-review"), proof("client-disclosure"),
        )
        service = ProjectProposals(journal, lookup=lambda sc, pin: proposal if pin == proposal.digest else None,
                                   draft_ready=current_inputs(shortlist, availability))
        sequence = service.record_draft(scope, "manager", "draft", 1, sequence, proposal.digest).sequence
        for artist in people:
            record(artist, Step.ARTIST_REVIEW, artifact=proposal.digest)
        record("reviewer", Step.INTERNAL_REVIEW, artifact=proposal.digest)
        draft = service.client_draft(scope, "client")
        record("client", Step.CLIENT_REVIEW, artifact=proposal.digest)
        financial = commercial_scenarios(proposal, fixture.now.date(), fixture.show.date(), rights_cleared=True)[0]
        internal_total = service.internal_estimate(scope, "manager")["totals"][0]["contribution_minor"]
        assert internal_total == financial["contribution_minor"] == 180_000
        # A conflicting calendar entry invalidates the previously pinned availability.
        busy = fixture.calendar(fixture.artist, 2, busy=(Window(fixture.show, fixture.show + timedelta(hours=1)),))
        ledger.publish(busy)
        try:
            service.start_production(scope, "manager", "start", 1, sequence, proposal.digest, proof("start"))
        except ProjectDenied:
            pass
        else:
            raise AssertionError("calendar change unexpectedly allowed production")
        ledger.publish(fixture.calendar(fixture.artist, 3))
        started = service.start_production(scope, "manager", "start", 1, sequence, proposal.digest, proof("start"))
        assert started.operation.step is Step.START
        policy.revoke(people[0], scopes[people[0]], delegate="manager")
        try:
            journal.read(scope, "manager")
        except ProjectDenied:
            pass
        else:
            raise AssertionError("revoked manager mandate unexpectedly granted journal access")
        return {"client_draft_deliverables": len(draft["deliverables"]), "reviewed_team_size": len(people),
                "financial_contribution_minor": financial["contribution_minor"], "currency": financial["currency"],
                "blocked_after_calendar_conflict": True, "production_review_after_calendar_restore": True,
                "blocked_after_mandate_withdrawal": True}
    finally:
        journal.close()
        ledger.close()
        policy.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
