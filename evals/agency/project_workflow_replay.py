"""Run the manager's synthetic agency workflow with no network or model weights."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

from vjstv.agency.briefs import Document, Field as BriefField, diff
from vjstv.agency.calendar import (
    Calendar, CalendarLedger, Demand, Phase, Resource, ResourceKind, Window, plan_from_brief,
)
from vjstv.agency.matching import (
    Authority, Basis, Feature, Gate, GateDecision, Matcher, PairReview, Quantity, Quote, Scope as MatchingScope,
)
from vjstv.agency.matching_adapters import agency_pair_access, artist_from_card, calendar_gate, project_from_brief
from vjstv.agency.opportunities import (
    Category, DiscoveryQuery, MatchScope, Notice, NoticeState, RecordedSource, Source, SourceKind, Watchlist,
    agency_authorizer,
)
from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope as AgencyScope
from vjstv.agency.project_adapters import (
    agency_project_access, availability_artifact, commercial_scenarios, current_inputs, qualified_brief,
    shortlist_artifact,
)
from vjstv.agency.project_proposals import (
    ArtistShare, Deliverable, DeliverableFee, Fee, ProjectProposals, Proposal, manager_checklist,
)
from vjstv.agency.projects import (
    Milestone, Operation, ProjectConflict, ProjectDenied, ProjectJournal, ProjectPlan, Scope, Step,
)
from vjstv.agency.roster import (
    AvailabilitySignal, Basis as PortfolioBasis, Capability, CapabilityKind, CreditPin, Identity,
    PortfolioClip, Preferences, Profile, ProfileRegister, Representation, Roster, TalentKind, TalentRequest, ViewField,
    agency_access,
)
from vjstv.agency.team_matching import TeamMatcher, calendar_team_review
from vjstv.contracts import Decision, EvidenceRef, Visibility, require_version
from vjstv.media import Segment

FIXTURE = Path(__file__).with_name("project-workflow.v1.json")
HOUR = timedelta(hours=1)
ZERO = timedelta(0)
MANAGER = "manager"
CLIENT = "client"
REVIEWER = "reviewer"
LABELS = dict(zip(Phase, (Deliverable.INSTALLATION, Deliverable.REHEARSAL, Deliverable.PERFORMANCE,
                         Deliverable.TEARDOWN), strict=True))


def run():
    fixture = json.loads(FIXTURE.read_bytes())
    require_version(fixture["schema_version"])
    now = datetime.fromisoformat(fixture["clock"])
    expires = now + timedelta(days=40)
    tenant = fixture["tenant"]
    people = {row["id"]: row for row in fixture["people"]}
    selected = tuple(fixture["selected"])
    resources = {person: Resource(ResourceKind.PERSON, person) for person in people}
    equipment = Resource(ResourceKind.EQUIPMENT, fixture["equipment"])
    refs = {}

    def proof(key, revision="synthetic-v1"):
        ref = EvidenceRef(key, revision, "fixtures/agency/project-workflow", Visibility.PRIVATE, True)
        refs[key, revision] = ref
        return ref

    source = Source(tenant, "festival", SourceKind.FESTIVAL_FEED, proof("source-admission"), expires, 10)

    def notice(date, sequence):
        revision = f"notice-v{sequence}"
        return Notice(source.source_id, "opening", sequence, now, "fixture-organizer", "2027", "facade",
                      "Synthetic festival projection", NoticeState.OPEN,
                      Document(proof("festival-brief", revision), fixture["brief"].format(date=date)))

    original = notice(fixture["date"], 1)
    scope = Scope(tenant, original.project_id)
    matching_scope = MatchingScope(tenant, MANAGER)
    search = MatchScope(tenant, MANAGER, selected[0], people[selected[0]]["country"], "individual",
                        frozenset({people[selected[0]]["skill"]}))
    fields = frozenset({Field.BRIEF, Field.FEES, Field.FIT, Field.PORTFOLIO})
    roles = {MANAGER: Role.MANAGER, CLIENT: Role.CLIENT, REVIEWER: Role.REVIEWER,
             **dict.fromkeys(people, Role.ARTIST)}

    with ExitStack() as stack:
        policy = AgencyPolicy(clock=lambda: now)
        stack.callback(policy.close)
        watch = Watchlist(
            (source,), admit=lambda src, ref: src == source and ref.reviewed,
            reviewer_allowed=lambda actor, scope, project: actor == REVIEWER and scope == tenant,
            matching_allowed=agency_authorizer(
                policy, lambda sc, project: context(sc.principal, sc.creator_id, Action.SHORTLIST, fields)
            ),
            opted_in=lambda sc: (profile := register.read(tenant, sc.creator_id)) is not None
            and profile.opt_in_until > now,
            clock=lambda: now,
        )
        stack.callback(watch.close)

        def context(actor, subject, action, field_scope):
            return policy.issue_context(actor, tenant, scope.project, subject, Purpose.MATCHING,
                                        field_scope, now + timedelta(minutes=5), action=action)

        def admit(notice):
            watch.refresh(tenant, source.source_id, RecordedSource(((notice,),)))
            card = watch.inspect(REVIEWER, tenant, notice.project_id)
            policy.provision_project(tenant, notice.project_id, card.brief.revision)
            watch.approve(REVIEWER, tenant, notice.project_id, card.revision,
                          f"review-v{notice.sequence}", now + timedelta(days=5))

        admit(original)
        for actor, role in roles.items():
            policy.provision_member(tenant, scope.project, actor, role)

        register, identities, consent_by_artist = ProfileRegister(), {}, {}
        for person, row in people.items():
            policy.admit_verified_subject(tenant, person, person)
            consent = AgencyScope(tenant, scope.project, person, Purpose.MATCHING, fields, now, expires)
            consent_by_artist[person] = consent
            policy.consent(person, consent)
            policy.delegate(person, MANAGER, consent)
            for actor, actions in (
                (MANAGER, (Action.READ, Action.DRAFT, Action.SHORTLIST)),
                (CLIENT, (Action.READ, Action.REVIEW)),
                (REVIEWER, (Action.APPROVE,)),
                (person, (Action.DRAFT,)),
            ):
                for action in actions:
                    policy.provision_grant(actor, consent, action)
            credit = CreditPin(f"credit-{person}", person, row["role"], f"work-{person}", proof(f"credit-{person}"))
            identities[person] = Identity(person, TalentKind.ARTIST, (proof(f"identity-{person}"),), (credit,))
            clip = PortfolioClip(f"edition-{person}", Segment(f"segment-{person}", f"recording-{person}", 0, 1000),
                                 credit.target_id, credit.credit_id, proof(f"portfolio-{person}"))
            capability = Capability(row["skill"], CapabilityKind.TECHNIQUE, PortfolioBasis.VERIFIED,
                                    proof(f"skill-{person}"), credit.credit_id)
            mandate = Representation(MANAGER, frozenset({"FR"}), frozenset({"festival"}), frozenset(),
                                     now, expires, proof(f"representation-{person}"))
            preferences = Preferences(row["country"], mandate.countries, True, mandate.project_kinds, frozenset(),
                                      proof(f"preferences-{person}"))
            register.record(Profile(tenant, person, "portfolio-v1", expires, proof(f"opt-in-{person}"),
                                    (clip,), (capability,), (mandate,), preferences), expected=None)

        revision, sequence = 1, 0
        calendar_revision = None
        ledger = CalendarLedger(
            ":memory:", clock=lambda: now,
            authorize=lambda actor, plan, intent: actor == MANAGER and plan.tenant_id == tenant,
            current_project=lambda *_: calendar_revision,
            admit_calendar=lambda _resource, ref: ref.reviewed,
            approve_person=lambda *_: False,
            transfer_time=lambda *_: None,
        )
        stack.callback(ledger.close)
        available_from = now
        for resource in (*resources.values(), equipment):
            ledger.publish(Calendar(resource, 1, proof(f"calendar-{resource.resource_id}"), now, expires,
                                    (Window(available_from, expires),)))

        def affected(actor):
            return (actor,) if actor in people else selected

        access = agency_project_access(
            policy,
            lambda sc, actor, rev, step, action, fields: (
                context(actor, subject, action, fields) for subject in affected(actor)
            ),
            lambda sc, actor, rev, step: affected(actor),
            lambda sc: revision if sc == scope else None,
            lambda sc, actor: roles.get(actor),
        )
        journal = ProjectJournal(authorize=access, evidence_current=lambda _, actor, ref: ref.reviewed, clock=lambda: now)
        stack.callback(journal.close)

        def record(actor, step, **data):
            nonlocal sequence
            op = Operation(f"step-{sequence + 1}", sequence, revision, step, proof(f"record-{sequence + 1}"), **data)
            receipt = journal.append(scope, actor, op)
            sequence = receipt.sequence
            return receipt

        query = DiscoveryQuery(frozenset({Category.FESTIVAL}), frozenset({"FR"}),
                               artistic_terms=frozenset({"Geometrie abstraite"}))

        def discovered():
            row, = watch.matching(search, query=query)["opportunities"]
            brief = watch.brief_for_match(search, scope.project, row["revision"])
            assert brief.revision == row["brief"]["revision"]
            return row, brief

        def build_plan(brief, participants):
            equipment_demand = Demand(equipment, ZERO, ZERO, ZERO)
            demands = tuple(Demand(resources[person], timedelta(hours=people[person]["travel_hours"]), ZERO, HOUR)
                            for person in participants)
            return plan_from_brief(tenant, "fixture-working-plan", brief, dict.fromkeys(Phase, HOUR),
                                   (*demands, equipment_demand), "courtyard")

        def calendar_signal(request):
            plan = build_plan(brief, (request.subject_id,))
            status = ledger.availability(request.principal, plan)
            return AvailabilitySignal(status, available_from, expires, (proof(f"availability-{request.subject_id}",
                                                                               plan.fingerprint),))

        roster = Roster(
            register.read, identities.get,
            access=agency_access(policy, lambda request, field: context(request.principal, request.subject_id,
                                                                       Action.READ, frozenset({Field(field.value)}))),
            evidence_allowed=lambda _, ref: ref.reviewed, segment_allowed=lambda *_: True,
            availability=calendar_signal, clock=lambda: now,
        )

        def cards(brief, plan):
            rows = {}
            for person, row in people.items():
                request = TalentRequest(tenant, MANAGER, scope.project, person, MANAGER,
                                        brief.get(BriefField.LOCATION).country, "festival",
                                        plan.work.start, plan.work.end)
                rows[person] = roster.view(request, frozenset({ViewField.FIT, ViewField.PORTFOLIO}))
            return rows

        def proof_for(source_id, revision):
            return refs.get((source_id, revision))

        def project_and_artists(brief):
            plan = build_plan(brief, selected)
            talent_cards = cards(brief, plan)
            artists = tuple(
                artist_from_card(tenant, card, proof_for, group=row["country"], proof=(proof(f"profile-{person}"),),
                                 styles=(Feature("geometric", Basis.DECLARED, proof(f"style-{person}")),))
                for person, row in people.items() if (card := talent_cards[person]) is not None
            )
            pin = proof("reviewed-brief", brief.revision)
            project = project_from_brief(
                tenant, brief, kind="festival", proof=(pin,),
                styles=(Feature("geometric", Basis.DECLARED, pin),),
                requirements=lambda role: (frozenset({fixture["capabilities_by_role"][role]}), frozenset()),
                quote_currency="EUR", minor_unit_exponent=2, budget_minor=fixture["budget_minor"],
                fixed_cost_minor=10_000, capacity=(Quantity(equipment.resource_id, 1),),
                equipment_for=lambda role: (Quantity(equipment.resource_id, 1),) if role == "mapping" else (),
            )
            return project, artists

        def review(sc, project, artist, role):
            person = artist.pin.record_id
            row = people[person]
            card = cards(brief, build_plan(brief, selected))[person]
            if card is None:
                return None
            eligibility = card["fields"]["fit"]["result"]
            applicant = replace(search, creator_id=person, country=row["country"],
                                verified_skills=frozenset({row["skill"]}))
            active = watch.brief_for_match(applicant, scope.project, lead["revision"])
            availability = calendar_gate(ledger, sc.principal, build_plan(brief, (person,)),
                                         (proof(f"calendar-check-{person}", brief.revision),))
            verdicts = {
                Gate.OPPORTUNITY: Decision.ALLOW if active is not None and active.revision == project.pin.revision
                else Decision.DENY,
                Gate.MANDATE: {"eligible_for_review": Decision.ALLOW, "not_suitable": Decision.DENY}.get(
                    eligibility, Decision.REVIEW
                ),
            }
            checks = tuple(availability if gate is Gate.AVAILABILITY else GateDecision(
                gate, verdicts.get(gate, Decision.ALLOW), (proof(f"fixture-review-{gate.value}", brief.revision),)
            ) for gate in Gate)
            return PairReview(project.pin, artist.pin, role.seat_id, checks,
                              Quote("EUR", row["fee_minor"], row["travel_minor"], 0, (proof(f"quote-{person}"),)),
                              frozenset({person}))

        engine = Matcher(Authority(
            agency_pair_access(policy, lambda sc, _proj, artist: context(
                sc.principal, artist.record_id, Action.SHORTLIST, fields
            )), lambda sc, ref: sc == matching_scope and ref.reviewed, review,
        ))
        matcher = TeamMatcher(engine, review_team=calendar_team_review(
            ledger, lambda sc, proj, rows: build_plan(brief, sorted({p for row in rows for p in row.people})),
            lambda *_: (proof("combined-calendar", brief.revision),),
        ))

        def qualify(step):
            pin = qualified_brief(scope, brief, proof("reviewed-brief", brief.revision))
            blocks = calendar_plan.blocks
            milestones = tuple(
                Milestone(block.phase.value, block.phase.value, selected[index % len(selected)],
                          block.window.start, block.window.end,
                          depends_on=(blocks[index - 1].phase.value,) if index else (),
                          checks=("venue-media-server", "sdi", "sound-limit-72-dba"))
                for index, block in enumerate(blocks)
            )
            plan = ProjectPlan(pin, selected, CLIENT, REVIEWER, milestones)
            record(MANAGER, step, plan=plan, **({"target": "revised-show-date"} if step is Step.REVISE else {}))
            return plan

        def shortlist(state):
            return shortlist_artifact(state, matcher, matching_scope, project, artists, lambda person: person)

        def available(state, digest):
            return availability_artifact(state, ledger, MANAGER, calendar_plan, lambda person: (person,),
                                         lambda phase: phase.value, digest)

        proposals = {}
        service = ProjectProposals(journal, lookup=lambda _, pin: proposals.get(pin),
                                   draft_ready=current_inputs(shortlist, available))

        def prepare(plan):
            nonlocal sequence
            state = journal.read(scope, MANAGER)
            chosen = shortlist(state)
            record(MANAGER, Step.SHORTLIST, artifact=chosen)
            confirmed = available(state, chosen)
            record(MANAGER, Step.AVAILABILITY, artifact=confirmed, valid_until=now + 2 * HOUR)
            proposal = Proposal(
                scope, revision, brief.revision, chosen, confirmed, now.date(),
                tuple(DeliverableFee(milestone.id, LABELS[block.phase],
                                     Fee("EUR", fixture["client_total_minor"] // len(plan.milestones),
                                         5000, people[milestone.owner]["travel_minor"] // 2, 0, 2000, (ArtistShare(
                                             milestone.owner, people[milestone.owner]["fee_minor"] // 2,
                                             fixture["commission_bps"],
                                         ),)))
                      for milestone, block in zip(plan.milestones, calendar_plan.blocks, strict=True)),
                (), proof("price-review", brief.revision), proof("client-disclosure", brief.revision),
            )
            proposals[proposal.digest] = proposal
            sequence = service.record_draft(scope, MANAGER, f"draft-{revision}", revision, sequence,
                                            proposal.digest).sequence
            approvals = [record(artist, Step.ARTIST_REVIEW, artifact=proposal.digest) for artist in selected]
            approvals.append(record(REVIEWER, Step.INTERNAL_REVIEW, artifact=proposal.digest))
            draft = service.client_draft(scope, CLIENT)
            approvals.append(record(CLIENT, Step.CLIENT_REVIEW, artifact=proposal.digest))
            return proposal, draft, [
                {"reviewer": event.actor, "step": event.operation.step.value, "proposal_digest": event.operation.artifact,
                 "project_revision": event.operation.revision, "evidence": event.operation.to_wire()["evidence"]}
                for event in approvals
            ]

        lead, brief = discovered()
        initial_brief = brief
        calendar_revision = brief.revision
        calendar_plan = build_plan(brief, selected)
        record(MANAGER, Step.LEAD)
        plan = qualify(Step.QUALIFY)
        project, artists = project_and_artists(brief)
        artist = next(item for item in artists if item.pin.record_id == selected[0])
        recommended = engine.match_projects(matching_scope, artist, (project,))
        staffing = matcher.staff_project(matching_scope, project, artists)
        without_kit = matcher.staff_project(matching_scope, replace(project, capacity=()), artists)
        initial, initial_draft, _ = prepare(plan)

        revised = notice(fixture["revised_date"], 2)
        admit(revised)
        old_lead_invalidated = watch.brief_for_match(search, scope.project, lead["revision"]) is None
        lead, brief = discovered()
        calendar_revision = brief.revision
        calendar_plan = build_plan(brief, selected)
        revision += 1
        plan = qualify(Step.REVISE)
        try:
            record(CLIENT, Step.CLIENT_REVIEW, artifact=initial.digest)
        except ProjectConflict:
            stale_approval_blocked = True
        else:
            raise AssertionError("an old approval was applied to the revised project")
        booking = Calendar(resources[selected[0]], 2, proof("tour-conflict", brief.revision), now, expires,
                           (Window(now, expires),), (calendar_plan.work,))
        ledger.publish(booking)
        project, artists = project_and_artists(brief)
        blocked = matcher.staff_project(matching_scope, project, artists)
        assert not any(team["complete"] for team in blocked["teams"])
        ledger.publish(replace(booking, sequence=3, evidence=proof("tour-resolved", brief.revision), busy=()))
        proposal, draft, approvals = prepare(plan)
        checklist = manager_checklist(journal, scope, MANAGER)
        estimate = service.internal_estimate(scope, MANAGER)
        simulation = commercial_scenarios(proposal, now.date(), calendar_plan.work.start.date(),
                                          rights_cleared=True)[0]
        assert estimate["totals"][0]["contribution_minor"] == simulation["contribution_minor"]
        sequence = service.start_production(scope, MANAGER, "start", revision, sequence, proposal.digest,
                                            proof("simulation-start", brief.revision)).sequence
        now = calendar_plan.blocks[0].window.end
        first = plan.milestones[0]
        record(first.owner, Step.DELIVER, target=first.id)
        record(CLIENT, Step.ACCEPT, target=first.id)
        record(MANAGER, Step.CANCEL, target="synthetic-partial-cancellation")
        settlement = service.settlement(scope, MANAGER, now.date())
        policy.revoke(selected[0], consent_by_artist[selected[0]], delegate=MANAGER)
        try:
            journal.read(scope, MANAGER)
        except ProjectDenied:
            mandate_revocation_blocked = True
        else:
            raise AssertionError("withdrawn mandate was accepted")

        return {
            "schema_version": "1", "fixture": FIXTURE.name, "simulation_only": True,
            "discovery": lead, "artist_opportunities": recommended, "client_staffing_for_manager": staffing,
            "staffing_without_approved_venue_equipment": without_kit,
            "change_order": diff(initial_brief, brief), "old_lead_invalidated": old_lead_invalidated,
            "stale_approval_blocked": stale_approval_blocked, "staffing_during_tour_conflict": blocked,
            "manager_checklist": checklist, "client_draft": draft, "initial_client_draft": initial_draft,
            "private_compensation_estimate": estimate, "private_partial_settlement": settlement,
            "approval_receipts": approvals,
            "mandate_revocation_blocked": mandate_revocation_blocked,
        }


def block_external_actions(event, _):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.posix_spawn", "os.exec"}:
        raise PermissionError("offline rehearsal cannot open sockets or run commands")


if __name__ == "__main__":
    sys.addaudithook(block_external_actions)
    print(json.dumps(run(), indent=2))
