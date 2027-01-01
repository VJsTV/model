"""Run one recorded opportunity through the pinned project journal and proposal service."""
from dataclasses import replace
from datetime import timedelta

from test_talent_calendar import CalendarFixture
from vjstv.agency.briefs import Document, Field as BriefField, extract
from vjstv.agency.opportunities import MatchScope, Notice, NoticeState, RecordedSource, Source, SourceKind, Watchlist
from vjstv.agency.calendar import Command, Intent as CalendarIntent, Resource, ResourceKind
from vjstv.agency.matching import (
    Authority, Gate, GateDecision, Matcher, PairReview, Pin, Project, Quantity, Quote,
    Role as MatchingRole, Scope as MatchingScope,
)
from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope as AgencyScope
from vjstv.agency.project_adapters import (
    agency_project_access, availability_artifact, commercial_scenarios, current_inputs, qualified_brief,
    shortlist_artifact,
)
from vjstv.agency.project_proposals import ArtistShare, Deliverable, DeliverableFee, Fee, ProjectProposals, Proposal
from vjstv.agency.projects import Milestone, Operation, ProjectConflict, ProjectDenied, ProjectJournal, ProjectPlan, Scope, Step
from vjstv.agency.team_matching import TeamMatcher, calendar_team_review
from vjstv.contracts import Decision, EvidenceRef, Visibility

from .pilot_roster import shortlisted_portfolios


def proof(key, revision="synthetic-v1"):
    return EvidenceRef(key, revision, "fixtures/agency/project-workflow", Visibility.PRIVATE, True)


def find_lead(fixture, policy, context, notice, actor):
    def opted_in(scope):
        ctx = context(scope.principal, scope.creator_id, Action.READ, frozenset({Field.FIT}))
        return policy.authorize(scope.principal, ctx, Action.READ).result is Decision.ALLOW

    source = Source(fixture.tenant, notice.source_id, SourceKind.FESTIVAL_FEED, proof("recorded-feed"),
                    fixture.now + timedelta(days=14), 14)
    watch = Watchlist((source,), admit=lambda _, evidence: evidence.reviewed,
                      reviewer_allowed=lambda reviewer, tenant, project: (
                          reviewer, tenant, project) == ("reviewer", fixture.tenant, fixture.project),
                      matching_allowed=lambda scope, project: scope.tenant_id == fixture.tenant and project == fixture.project,
                      opted_in=opted_in, clock=lambda: fixture.now)
    try:
        watch.refresh(fixture.tenant, source.source_id, RecordedSource(((notice,),)))
        candidate = watch.inspect("reviewer", fixture.tenant, fixture.project)
        watch.approve("reviewer", fixture.tenant, fixture.project, candidate.revision, "lead-review",
                      fixture.now + timedelta(days=5))
        view = MatchScope(fixture.tenant, "manager", actor, "FR", "individual", frozenset({"mapping"}))
        lead, = watch.matching(view)["opportunities"]
        return lead
    finally:
        watch.close()


def recheck_unrelated_opportunity(raw, artist):
    """Use a separate current project mandate to check that the brand veto is narrowly scoped."""
    fixture = CalendarFixture()
    fixture.now += timedelta(days=30)
    text = raw["notice"].replace("2027-01-16", "2027-02-20").replace("2027-01-18", "2027-02-25")
    notice = Notice("fixture-feed", "unrelated-call", 1, fixture.now, "another-venue", "light-week",
                    "projection-brief", "Open light festival", NoticeState.OPEN,
                    Document(proof("unrelated-notice"), text))
    fixture.project = notice.project_id
    policy = AgencyPolicy(clock=lambda: fixture.now)
    try:
        policy.provision_project(fixture.tenant, fixture.project, "unrelated-r1")
        policy.provision_member(fixture.tenant, fixture.project, "manager", Role.MANAGER)
        policy.admit_verified_subject(fixture.tenant, artist, artist)
        consent = AgencyScope(fixture.tenant, fixture.project, artist, Purpose.MATCHING, frozenset({Field.FIT}),
                              fixture.now, fixture.now + timedelta(days=10))
        policy.consent(artist, consent)
        policy.delegate(artist, "manager", consent)
        policy.provision_grant("manager", consent, Action.READ)

        def context(actor, subject, action, fields):
            return policy.issue_context(actor, fixture.tenant, fixture.project, subject, Purpose.MATCHING, fields,
                                        fixture.now + timedelta(minutes=5), action=action)

        return find_lead(fixture, policy, context, notice, artist)
    finally:
        policy.close()


def run(raw, variant, campaign_for):
    fixture = CalendarFixture()
    notice = Notice("fixture-feed", "n1", 1, fixture.now, raw["organizer"], raw["edition"], "projection-brief",
                    raw["title"], NoticeState.OPEN, Document(proof("notice"), raw["notice"]))
    fixture.project = notice.project_id
    scope = Scope(fixture.tenant, fixture.project)
    people = tuple(resource.resource_id for resource in (fixture.artist, fixture.crew))
    brief = extract(scope.project, (Document(proof("client-brief"), raw["client_brief"]),))
    if variant == "contradictory_evidence":
        brief = extract(scope.project, (Document(proof("client-brief"), raw["client_brief"]),
                                        Document(proof("contradiction"), "Budget: EUR 1900")))
        if brief.get(BriefField.BUDGET) is not None:
            raise AssertionError("contradictory budget was accepted")
        return {"project_id": scope.project, "stage": "withheld", "reason": "contradictory_evidence",
                "questions": [question.to_wire() for question in brief.questions]}
    brief_pin = qualified_brief(scope, brief, proof("brief", brief.revision))
    fixture.revision = brief.revision
    calendar_plan = fixture.plan()
    ledger = fixture.ledger()
    policy = AgencyPolicy(clock=lambda: fixture.now)
    active_revision = 1
    policy.provision_project(scope.tenant, scope.project, brief.revision)
    for actor, role in (("manager", Role.MANAGER), ("client", Role.CLIENT), ("reviewer", Role.REVIEWER),
                        *((artist, Role.ARTIST) for artist in people)):
        policy.provision_member(scope.tenant, scope.project, actor, role)
    alternate = Resource(ResourceKind.PERSON, "artist-c")
    for artist in (*people, alternate.resource_id):
        policy.admit_verified_subject(scope.tenant, artist, artist)
        consent = AgencyScope(scope.tenant, scope.project, artist, Purpose.MATCHING,
                              frozenset({Field.BRIEF, Field.FEES, Field.FIT, Field.PORTFOLIO}),
                              fixture.now, fixture.now + timedelta(days=30))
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
        lambda sc: active_revision if sc == scope else None,
        lambda sc, actor: {"manager": Role.MANAGER, "client": Role.CLIENT, "reviewer": Role.REVIEWER}.get(
            actor, Role.ARTIST if actor in people else None
        ),
    )
    journal = ProjectJournal(authorize=access, evidence_current=lambda _, actor, ref: ref.reviewed,
                             clock=lambda: fixture.now)

    sequence = 0

    def record(actor, step, **data):
        nonlocal sequence
        op = Operation(f"step-{sequence + 1}", sequence, active_revision, step,
                       proof(f"record-{sequence + 1}"), **data)
        receipt = journal.append(scope, actor, op)
        sequence = receipt.sequence
        return receipt

    def can_match(sc, project, artist):
        ctx = context(sc.principal, artist.record_id, Action.SHORTLIST, frozenset({Field.FIT, Field.BRIEF}))
        return policy.authorize(sc.principal, ctx, Action.SHORTLIST).result is Decision.ALLOW

    def review(sc, project, artist, role):
        talent = talent_cards[artist.pin.record_id]["fields"]["fit"]["result"]
        fit = {"eligible_for_review": Decision.ALLOW, "not_suitable": Decision.DENY}.get(talent, Decision.REVIEW)
        checks = tuple(GateDecision(gate, fit if gate in {Gate.MANDATE, Gate.AVAILABILITY} else Decision.ALLOW,
                                    (proof(gate.value),)) for gate in Gate)
        return PairReview(project.pin, artist.pin, role.seat_id, checks,
                          Quote("EUR", 65_000 if artist.pin.record_id == alternate.resource_id else 60_000,
                                4_000, 0, (proof("quote"),)), frozenset({artist.pin.record_id}))

    try:
        lead = find_lead(fixture, policy, context, notice, people[0])
        resources = (*fixture.resources, alternate)
        for resource in resources:
            ledger.publish(fixture.calendar(resource))
        record("manager", Step.LEAD)
        phase_ids = {block.phase: block.phase.value for block in calendar_plan.blocks}
        journal_plan = ProjectPlan(brief_pin, people, "client", "reviewer", tuple(
            Milestone(block.phase.value, block.phase.value, people[index % len(people)],
                      block.window.start, block.window.end, checks=("technical-review",))
            for index, block in enumerate(calendar_plan.blocks)
        ))
        record("manager", Step.QUALIFY, plan=journal_plan)
        technical = {"mapping": ("facade-projection", "shared-projector"),
                     "electronics": ("synchronized-electronics", None)}
        project = Project(
            Pin(scope.tenant, scope.project, brief.revision, (brief_pin,)), "festival", "FR",
            tuple(MatchingRole(f"seat-{role}", role, frozenset({technical[role][0]}), frozenset(),
                               (proof(f"role-{role}", brief.revision),),
                               (Quantity(technical[role][1], 1),) if technical[role][1] else ())
                  for role in sorted({item.role for item in brief.get(BriefField.CREW)})),
            (), None, brief.get(BriefField.BUDGET).currency, int(brief.get(BriefField.BUDGET).maximum * 100),
            10_000, (Quantity("shared-projector", 1),),
        )
        people_roles = tuple((person, role, technical[role][0]) for person, role in (
            *zip(people, ("mapping", "electronics")), (alternate.resource_id, "electronics"),
        ))
        talent_cards, candidates = shortlisted_portfolios(fixture, ledger, policy, context, people_roles, proof)

        def team_plan(sc, project, rows):
            selected = {person for row in rows for person in row.people}
            return fixture.plan(resources=tuple(resource for resource in resources
                                                if resource.kind is ResourceKind.EQUIPMENT
                                                or resource.resource_id in selected))

        matching = TeamMatcher(Matcher(Authority(can_match, lambda _, ref: ref.reviewed, review)),
                               review_team=calendar_team_review(ledger, team_plan, lambda *_: (proof("schedule"),)))

        def shortlist(state):
            return shortlist_artifact(state, matching, MatchingScope(scope.tenant, "manager"), project, candidates,
                                      lambda person: person)

        def availability(state, selected):
            return availability_artifact(state, ledger, "manager", calendar_plan, lambda person: (person,),
                                         phase_ids.get, selected)

        state = journal.read(scope, "manager")
        selection = matching.staff_project(MatchingScope(scope.tenant, "manager"), project, candidates)
        selected = shortlist(state)
        if variant == "unavailable_model":
            return {"project_id": scope.project, "lead": lead, "shortlist": selection,
                    "project_brief": brief.to_wire(), "talent_card": talent_cards[people[0]], "stage": "withheld"}
        hold_plan = replace(calendar_plan, bundle_id="pilot-option")
        hold = ledger.apply(fixture.hold(hold_plan))
        if hold.state != "held":
            raise AssertionError("the reviewed team could not be held")
        # Clear the exercise hold before the proposal service independently rechecks availability.
        released = ledger.apply(Command("release-preview", "manager", CalendarIntent.RELEASE, hold_plan, hold.version))
        if released.state != "released":
            raise AssertionError("the exercise hold was not released")
        record("manager", Step.SHORTLIST, artifact=selected)
        available = availability(state, selected)
        record("manager", Step.AVAILABILITY, artifact=available, valid_until=fixture.now + timedelta(hours=2))
        labels = (Deliverable.INSTALLATION, Deliverable.REHEARSAL, Deliverable.PERFORMANCE, Deliverable.TEARDOWN)
        rates = raw["rates"]
        proposal = Proposal(
            scope, 1, brief.revision, selected, available, fixture.now.date(),
            tuple(DeliverableFee(milestone.id, label,
                                 Fee("EUR", rates["client_minor_per_milestone"], rates["crew_minor"],
                                     rates["travel_minor"], rates["usage_minor"], rates["contingency_minor"],
                                     (ArtistShare(milestone.owner, rates["creator_minor_per_milestone"], 1000),)))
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
        approvals = [event.to_wire() for event in journal.read(scope, "manager").reviews.values()]
        report = {"project_id": scope.project, "lead": lead, "shortlist": selection, "hold": hold.to_wire(),
                  "project_brief": brief.to_wire(), "client": draft, "project_approvals": approvals,
                  "proposal_digest": proposal.digest, "artist_id": people[0], "talent_card": talent_cards[people[0]]}
        if variant == "changed_date":
            moved = extract(scope.project, (Document(proof("client-change"), raw["client_brief"].replace(
                "2027-01-18", "2027-01-21")),))
            moved_plan = replace(journal_plan, brief=proof("moved-brief", moved.revision), milestones=tuple(
                replace(row, starts_at=row.starts_at + timedelta(days=3), due_at=row.due_at + timedelta(days=3))
                for row in journal_plan.milestones))
            active_revision = 2
            policy.provision_project(scope.tenant, scope.project, moved.revision)
            record("manager", Step.REVISE, plan=moved_plan, target="date-change")
            try:
                service.start_production(scope, "manager", "stale-start", 1, sequence, proposal.digest, proof("start"))
            except (ProjectDenied, ProjectConflict):
                return report | {"stage": "withheld", "reason": "stale_approval", "new_brief": moved.to_wire()}
            raise AssertionError("date change retained approval")

        def execute_project():
            nonlocal sequence
            started = service.start_production(scope, "manager", "start", 1, sequence, proposal.digest, proof("start"))
            sequence = started.sequence
            for milestone in journal_plan.milestones:
                fixture.now = milestone.due_at
                record(milestone.owner, Step.DELIVER, target=milestone.id)
                record("client", Step.ACCEPT, target=milestone.id)
            record("client", Step.FINAL_ACCEPT)
            settlement = service.settlement(scope, "manager", fixture.now.date())
            reconciliation = service.record_reconciliation(scope, "manager", "settlement", 1, sequence,
                                                            fixture.now.date(), proof("settlement"))
            sequence = reconciliation.sequence
            record("manager", Step.ARCHIVE)
            financial = commercial_scenarios(proposal, proposal.valued_on, fixture.show.date(), rights_cleared=True)[0]
            if financial["contribution_minor"] != settlement["totals"][0]["contribution_minor"]:
                raise AssertionError("settlement and financial simulator disagree")
            accepted = journal.read(scope, "manager")
            return report | {"stage": accepted.stage.value, "settlement": settlement, "financial": financial,
                             "report_client": draft | {"status": "accepted_simulation",
                                                       "accepted_deliverables": settlement["accepted_milestones"]},
                             "reconciliation": reconciliation.to_wire()}

        return campaign_for(report, variant, execute_project)
    finally:
        journal.close()
        ledger.close()
        policy.close()
