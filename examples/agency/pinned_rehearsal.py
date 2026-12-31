"""Exercise the agent's typed reads with the owning sessions' synthetic services."""

from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from functools import cached_property
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from vjstv.agency.agent_adapters import agency_authorization, engineering_reader
from vjstv.agency.agent_contracts import Access, Fact, FactKey as Key, Intent, Scope, Tool, digest, permit
from vjstv.contracts import Decision, EvidenceRef, Visibility
from vjstv.sandbox.snapshot import SourceSnapshot
from vjstv.sandbox.tools import ReadSource, RepositoryBroker, Tool as SandboxTool

from .rehearsal import NOW, run


def load(path):
    return json.loads(Path(path).read_bytes())


def block_external_actions(event, _):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.posix_spawn", "os.exec"}:
        raise PermissionError("offline rehearsal cannot open sockets or run commands")


def source_pins(report):
    pairs = set()

    def collect(value):
        if isinstance(value, dict):
            if {"evidence_id", "source_revision"} <= value.keys():
                pairs.add((value["evidence_id"], value["source_revision"]))
            for child in value.values():
                collect(child)
        elif isinstance(value, (tuple, list)):
            for child in value:
                collect(child)

    collect(report)
    return [{"evidence_id": key, "source_revision": revision} for key, revision in sorted(pairs)]


def check_agency_authority():
    from vjstv.agency.policy import Action, AgencyPolicy, Field, Purpose, Role, Scope as ConsentScope

    tenant, project, revision = "fixture-agency", "facade-brief", "brief-r1"
    actor, subject, owner = "fixture-manager", "fixture-artist", "fixture-owner"
    fields = frozenset({Field.FIT, Field.BRIEF})
    policy = AgencyPolicy(clock=lambda: NOW)
    try:
        policy.provision_project(tenant, project, revision)
        policy.provision_member(tenant, project, actor, Role.MANAGER)
        policy.admit_verified_subject(tenant, subject, owner)
        consent = ConsentScope(tenant, project, subject, Purpose.MATCHING, fields, NOW, NOW + timedelta(days=1))
        policy.consent(owner, consent)
        policy.delegate(owner, actor, consent)
        policy.provision_grant(actor, consent, Action.READ)
        context = policy.issue_context(actor, tenant, project, subject, Purpose.MATCHING, fields,
                                       NOW + timedelta(minutes=5), action=Action.READ)
        scope = Scope(tenant, project, revision, context.policy_revision)
        authorize = agency_authorization(policy, lambda *_: context, lambda *_: subject,
                                         lambda requested: requested.revision == revision)
        allowed = permit(authorize, actor, scope, Intent.STAFF, Access.TOOL)
        foreign = permit(authorize, actor, replace(scope, tenant="foreign-tenant"), Intent.STAFF, Access.TOOL)
        wrong_purpose = permit(authorize, actor, scope, Intent.BRANDS, Access.TOOL)
        policy.revoke(owner, consent, delegate=actor)
        revoked = permit(authorize, actor, scope, Intent.STAFF, Access.TOOL)
        return {"agency_scope_verified": allowed, "cross_tenant_context_blocked": not foreign,
                "cross_purpose_context_blocked": not wrong_purpose, "revoked_context_blocked": not revoked}
    finally:
        policy.close()


class Projections:
    """Exercise owners' code and admit only the synthetic typed projections."""

    def __init__(self):
        self.lineage = {}
        self.gates = {}

    def talent(self):
        from test_talent_roster import RosterTests, ViewField

        fixture = RosterTests()
        fixture.setUp()
        try:
            fit = fixture.view(fields=frozenset({ViewField.FIT}))["fields"]["fit"]
            return fit, {Key.ELIGIBLE_ARTISTS: int(fit["result"] == "eligible_for_review")}
        finally:
            fixture.doCleanups()

    def leads(self):
        from evals.agency.opportunity_replay import FIXTURE, replay

        rows = replay(load(FIXTURE))["watchlist"]["opportunities"]
        return rows, {Key.LEAD_COUNT: len(rows), Key.LEAD_ID: rows[0]["project_id"]}

    @cached_property
    def matching(self):
        from evals.agency.matching_replay import FIXTURE, SCOPE, load as matching_inputs, proof
        from test_talent_calendar import CalendarFixture
        from vjstv.agency.calendar import Resource, ResourceKind
        from vjstv.agency.matching import Matcher
        from vjstv.agency.roster import Availability
        from vjstv.agency.team_matching import TeamMatcher, TeamReview

        raw = load(FIXTURE)
        artists, projects, authority = matching_inputs(raw)
        project = projects[raw["team_cases"][0]["project"]]
        fixture = CalendarFixture()
        resources = {name: Resource(ResourceKind.PERSON, name) for name in artists}
        ledger = fixture.ledger()
        try:
            for resource in (*resources.values(), fixture.projector):
                ledger.publish(fixture.calendar(resource))

            def availability(scope, requested, reviews):
                if scope != SCOPE or requested.pin != project.pin:
                    return None
                people = sorted({person for row in reviews for person in row.people})
                plan = fixture.plan(resources=(*[resources[name] for name in people], fixture.projector))
                decision = Decision.ALLOW if ledger.availability("manager", plan) is Availability.AVAILABLE else Decision.REVIEW
                return TeamReview(decision, tuple(fixture.calendar(resources[name]).evidence for name in people)
                                  or (proof("fixture-calendar"),))

            optimizer = TeamMatcher(Matcher(authority), review_team=availability)
            return project, optimizer.staff_project(SCOPE, project, artists.values())
        finally:
            ledger.close()

    def brief(self):
        project, _ = self.matching
        return {"brief_id": project.pin.record_id, "revision": project.pin.revision,
                "roles": [row.seat_id for row in project.roles]}, {Key.REQUIRED_SEATS: len(project.roles)}

    def team(self):
        _, result = self.matching
        best = next(row for row in result["teams"] if row["complete"])
        return result, {Key.FILLED_SEATS: len(best["assignments"])}

    def calendar(self):
        from test_talent_calendar import CalendarFixture
        from vjstv.agency.calendar import Command, Intent, Resource, ResourceKind, State

        fixture = CalendarFixture()
        result, _ = self.team()
        best = next(row for row in result["teams"] if row["complete"])
        people = tuple(Resource(ResourceKind.PERSON, row["artist_id"]) for row in best["assignments"])
        resources = (*people, fixture.projector)
        ledger = fixture.ledger()
        try:
            for resource in resources:
                ledger.publish(fixture.calendar(resource))
            plan = fixture.plan(resources=resources)
            availability = ledger.availability("manager", plan)
            hold = ledger.apply(fixture.hold(plan))
            fixture.revision = "revised-date-r2"
            expired = ledger.apply(Command("old-date", "manager", Intent.OPTION, plan, hold.version,
                                           fixture.now + timedelta(hours=1)))
            moved = fixture.plan("new-date", starts=fixture.show + timedelta(days=3), resources=resources)
            self.gates["old_hold_released_after_move"] = (
                expired.state is State.RELEASED and expired.outcome == "project_revision_stale"
                and ledger.availability("manager", moved) == availability
            )
            return {"availability": availability.value, "simulated_hold": hold.to_wire(), "plan": plan.to_wire(),
                    "citations": [asdict(fixture.calendar(resource).evidence) for resource in resources],
                    "released_hold": expired.to_wire()}, {
                Key.CALENDAR: availability.value,
            }
        finally:
            ledger.close()

    def prospects(self):
        from test_brand_clearance import Fixture

        rows = Fixture().advertiser.rows()
        return rows, {Key.PROSPECTS: len(rows), Key.INTENT: rows[0]["intent"]}

    def clearance(self):
        from test_brand_clearance import Fixture, NOW, Veto, proof

        fixture = Fixture()
        first = fixture.evaluate()
        fixture.review(vetoes=(Veto("artist-a", NOW, proof("artist-veto", private=True), brand_id="prism"),))
        revoked = fixture.evaluate()
        self.gates["creative_denied_after_veto"] = revoked.result is Decision.DENY
        return first.to_wire(), {Key.CLEARANCE: first.result.value}

    def packages(self):
        from evals.agency.sponsorship_integration import run as sponsorship

        report = sponsorship()
        self.gates["package_blocked_after_veto"] = report["draft_blocked_after_artist_veto"]
        return report, {Key.OPTIONS: len(report["quoted_options"]), Key.FEE_MINOR: report["combined_fee_minor"],
                        Key.CURRENCY: report["currency"]}

    def delivery(self):
        from evals.broadcast.sponsor_delivery_integration import run as observed_delivery
        from test_sponsor_delivery import Fixture, PlaybackState, obligation, playback

        report = observed_delivery()
        item = obligation()
        stalled = Fixture().wire(item, (playback(item, "frozen", 0, 30, state=PlaybackState.FROZEN),))
        self.gates["frozen_delivery_missed"] = stalled["state"] == "missed"
        self.gates["normal_playback_verified"] = report["verified_playable_seconds"] == "30"
        self.gates["audience_unknown"] = not report["unique_audience_available"]
        return {"normal": report, "frozen": stalled}, {
            Key.VERIFIED_MICROS: int(Decimal(stalled["verified_playable_seconds"]) * 1_000_000),
            Key.PAGE_RENDERS: report["verified_website_renders"], Key.DELIVERY: stalled["state"],
        }

    def programming(self):
        from test_editorial_programming import Fixture, SCOPE

        fixture = Fixture(from_fixture=True)
        report = fixture.programmer.plan(SCOPE, fixture.request, withdrawn=("premiere",))
        return report, {Key.PROGRAMMED_SECONDS: sum(row["proposed_organic_seconds"] for row in report["metrics"])}

    def finance(self):
        from vjstv.commercial.scenario import Scenario, evaluate

        report = evaluate(Scenario.parse(load("tests/fixtures/commercial/unit-economics.v1.json")))
        return report, {Key.CONTRIBUTION_MINOR: report["contribution_minor"], Key.CURRENCY: report["currency"]}

    def source(self, call, cancelled):
        body = b"# synthetic playback handler\nstatus = 'review_required'\n"
        revision = "c" * 40
        ref = EvidenceRef("playback-source", revision, "synthetic/repository", Visibility.PUBLIC, True)
        with TemporaryDirectory() as root:
            (Path(root) / "playback.py").write_bytes(body)
            snapshot = SourceSnapshot.capture(root, revision, {"playback.py": sha256(body).hexdigest()})
            broker = RepositoryBroker(snapshot, capabilities=frozenset({SandboxTool.READ}))
            read = engineering_reader(lambda _: broker, lambda _: (ReadSource("playback.py", 2, 2), ref))
            facts = tuple(row.fact for row in read(call, cancelled))
        return ref, facts

    def __call__(self, call, cancelled):
        if cancelled():
            raise PermissionError("cancelled")
        if call.tool is Tool.SOURCES:
            ref, facts = self.source(call, cancelled)
            sources = [{"evidence_id": ref.evidence_id, "source_revision": ref.source_revision}]
        else:
            services = {
                Tool.TALENT: self.talent, Tool.LEADS: self.leads, Tool.BRIEF: self.brief, Tool.TEAM: self.team,
                Tool.CALENDAR: self.calendar, Tool.PROSPECTS: self.prospects, Tool.CLEARANCE: self.clearance,
                Tool.PACKAGES: self.packages, Tool.DELIVERY: self.delivery, Tool.PROGRAMMING: self.programming,
                Tool.FINANCE: self.finance,
            }
            report, values = services[call.tool]()
            facts = tuple(Fact(key, value) for key, value in values.items())
            ref = EvidenceRef(f"{call.scope.resource}/{call.tool.value}", digest(report),
                              "synthetic/pinned-domain", Visibility.PRIVATE, True)
            sources = source_pins(report)
        self.lineage[ref.evidence_id] = {"tool": call.tool.value, "source_revision": ref.source_revision,
                                         "inputs": sources}
        return ref, facts


def summarize(result):
    return {
        "facts": {view["intent"]: {row["fact"]["key"]: row["fact"]["value"] for row in view["draft"]["findings"]}
                  for view in result["views"]},
        "gates": result["gates"],
        "read_only_calls": result["read_only_calls"],
        "verified_reviews": result["verified_reviews"],
        "stale_review_blocked": result["stale_review_blocked"],
        "external_actions": result["external_actions"],
    }


if __name__ == "__main__":
    sys.addaudithook(block_external_actions)
    projections = Projections()
    result = run(projections) | {"replay": "pinned-domain-agent", "gates": projections.gates | check_agency_authority(),
                                  "lineage": projections.lineage}
    expected = load(Path(__file__).with_name("pinned-rehearsal.expected.v1.json"))
    if expected != summarize(result):
        raise AssertionError(json.dumps(summarize(result), indent=2))
    print(json.dumps(result, indent=2, sort_keys=True))
