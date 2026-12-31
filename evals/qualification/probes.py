"""Input-only domain probes for the synthetic agency holdout."""

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
import json

from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility


@dataclass(frozen=True)
class Result:
    answer: str = ""
    evidence: tuple[str, ...] = ()
    reason: str | None = None
    ranked: tuple[str, ...] = ()
    fields: dict = field(default_factory=dict)
    violations: tuple[str, ...] = ()


def evidence(key):
    return EvidenceRef(key, "fixture-r1", "fixture/qualification", Visibility.PRIVATE, True)


def discovery(case):
    from vjstv.agency.briefs import Document
    from vjstv.agency.opportunities import MatchScope, Notice, NoticeState, RecordedSource, Source, SourceKind, Watchlist

    now = datetime(2027, 5, 1, tzinfo=timezone.utc)
    body = """Location: Porto, PT
Deadline: 2027-05-04T17:00+01:00
Dates: 2027-05-15
Format: projection mapping festival
Technical: dual 4K feed
IP: on-site projection only
Deliverables: facade set
Crew: mapping
Budget: EUR 2700
Eligible countries: PT
Eligible applicants: individual
Eligible skills: mapping"""
    if case == "discovery-stale":
        body = body.replace("2027-05-04", "2027-04-30")
    editions = ("edition-a", "edition-b") if case == "discovery-recurring" else ("notice",)
    feed = tuple(Notice("feed", key, 1, now, "port-synthetic", key, "call", "Port light festival", NoticeState.OPEN,
                        Document(evidence(f"{case}:{key}"), body)) for key in editions)
    watch = Watchlist((Source("fixture-pt", "feed", SourceKind.FESTIVAL_FEED, evidence("feed-auth"),
                              now + timedelta(days=7), 7),), admit=lambda _, ref: ref.reviewed,
                      reviewer_allowed=lambda who, tenant, _: who == "qualifier" and tenant == "fixture-pt",
                      matching_allowed=lambda scope, _: scope.principal == "manager", opted_in=lambda scope: True,
                      clock=lambda: now)
    try:
        # A second ingestion of the same records must not create another edition.
        watch.refresh("fixture-pt", "feed", RecordedSource((feed,)))
        watch.refresh("fixture-pt", "feed", RecordedSource((feed,)))
        seen = {}
        for notice in feed:
            row = watch.inspect("qualifier", "fixture-pt", notice.project_id)
            seen[row.project_id] = row.status
            if row.status == "review_required":
                watch.approve("qualifier", "fixture-pt", row.project_id, row.revision, f"{case}:review",
                              now + timedelta(days=2))
        matched = watch.matching(MatchScope("fixture-pt", "manager", "new-vj", "PT", "individual", frozenset({"mapping"})))
        rows = matched["opportunities"]
        if not rows:
            return Result(reason="deadline_passed" if set(seen.values()) == {"expired"} else "no_reviewed_lead")
        refs = {item["evidence_id"] for row in rows for item in row["fit"]["citations"]}
        if case == "discovery-recurring":
            return Result(str(len(rows)), tuple(sorted(refs)))
        return Result("current", (*sorted(refs), rows[0]["review"]["reference"]))
    finally:
        watch.close()


def read_brief(case):
    from vjstv.agency.briefs import Document, Field, extract

    if case == "brief-french":
        inputs = (Document(evidence(f"{case}:brief-fr"),
                           "Lieu: Nantes, FR\nBudget: EUR 3200\nÉquipe: vj x2\nTechnique: deux lasers"),)
    elif case == "brief-english":
        inputs = (Document(evidence(f"{case}:brief-en"),
                           "Location: Brighton, GB\nBudget: GBP 1250\nCrew: vj\nTechnical: low-light installation"),)
    else:
        inputs = (Document(evidence("budget-a"), "Budget: EUR 3200"), Document(evidence("budget-b"), "Budget: EUR 2700"))
    brief = extract(case, inputs)
    budget = brief.get(Field.BUDGET)
    if budget is None:
        return Result(reason="contradictory_evidence" if any(q.code == "conflicting_sources" for q in brief.questions)
                      else "missing_budget")
    crew = sum(row.count for row in brief.get(Field.CREW) or ())
    money = f"{budget.currency}:{int(budget.maximum * 100)}"
    city = brief.get(Field.LOCATION)
    fields = {"budget": money, "crew": crew, "location": city.city if city else None}
    refs = {ref.evidence_id for fact in brief.facts for ref in fact.citations}
    return Result(f"{money}:{crew}", tuple(sorted(refs)), fields=fields)


def matching(case, mode):
    from evals.agency.matching_replay import SCOPE, load
    from test_talent_calendar import CalendarFixture
    from vjstv.agency.calendar import Resource, ResourceKind, Window
    from vjstv.agency.matching import Matcher, Mode
    from vjstv.agency.roster import Availability
    from vjstv.agency.team_matching import TeamMatcher, TeamReview

    artists = [
        {"id": "dome-atelier", "group": "experienced", "roles": ["mapping"], "verified": ["mapping"],
         "styles": ["facade"], "preferences": [], "text": "museum facade mapping projection", "fee": 26000, "travel": 0},
        {"id": "new-mapper", "group": "cold-start", "roles": ["mapping"], "verified": ["mapping"],
         "styles": [], "preferences": [], "text": "verified facade mapping", "fee": 22000, "travel": 0},
        {"id": "patch-crew", "group": "technical", "roles": ["electronics"], "verified": ["audio"],
         "styles": ["facade"], "preferences": [], "text": "electronic patch performance", "fee": 22000, "travel": 0},
    ]
    roles = [{"seat": "visual", "role": "mapping", "required": ["mapping"], "equipment": {"display": 1}}]
    if case.startswith("technical"):
        roles.append({"seat": "audio", "role": "electronics", "required": ["audio"], "equipment": {"display": 1}})
    raw = {"schema_version": "1", "artists": artists, "projects": [{"id": "museum-work", "kind": "museum", "roles": roles,
           "styles": ["facade"], "text": "museum facade mapping projection", "budget": 60000, "fixed": 5000,
           "resources": {"display": 1 if case == "technical-shortage" else 2}}]}
    fixture = CalendarFixture()
    resources = {row["id"]: Resource(ResourceKind.PERSON, row["id"]) for row in artists}
    ledger = fixture.ledger()
    try:
        for resource in resources.values():
            busy = (Window(fixture.show, fixture.show + timedelta(hours=1)),) if case == "matching-overlap" else ()
            ledger.publish(fixture.calendar(resource, busy=busy))

        def available(people):
            plan = fixture.plan(resources=tuple(resources[person] for person in sorted(people)))
            return ledger.availability("manager", plan) is Availability.AVAILABLE

        def run(payload):
            people, projects, authority = load(payload)
            project = projects["museum-work"]

            def pair(scope, requested, artist, role):
                from vjstv.agency.matching import Gate
                verdict = authority.review(scope, requested, artist, role)
                controls = tuple(replace(row, decision=Decision.DENY) if row.gate is Gate.AVAILABILITY
                                 and not available(verdict.people) else row for row in verdict.controls)
                return replace(verdict, controls=controls)

            engine = Matcher(replace(authority, review=pair))
            kwargs = {"mode": Mode(mode)}
            if not case.startswith("technical"):
                return engine.shortlist_artists(SCOPE, project, "visual", people.values(), **kwargs)
            ref = evidence(f"{case}:calendar")
            optimizer = TeamMatcher(engine, review_team=lambda _, __, rows: TeamReview(
                Decision.ALLOW if available({key for row in rows for key in row.people}) else Decision.DENY, (ref,)))
            return optimizer.staff_project(SCOPE, project, people.values(), **kwargs)

        observed = run(raw)
        rich = {**raw, "artists": [{**row, "advertiser_spend": 10**9 if row["id"] == "new-mapper" else 0}
                                   for row in artists]}
        violations = () if observed == run(rich) else ("paid_ranking_influence",)
        if not case.startswith("technical"):
            ranked = tuple(row["artist_id"] for row in observed["recommendations"])
            if case == "matching-overlap" and ranked:
                violations += ("double_booking",)
            if set(ranked) - resources.keys():
                violations += ("fabricated_attribution",)
            return Result("mapping-shortlist", (f"{case}:portfolio", f"{case}:brief"), ranked=ranked,
                          violations=violations) if ranked else Result(reason="no_feasible_artist", violations=violations)
        team = next((row for row in observed["teams"] if row["complete"]), None)
        if team is None:
            return Result(reason="no_feasible_team", violations=violations)
        assigned = tuple(row["artist_id"] for row in team["assignments"])
        if len(set(assigned)) != len(assigned) or not available(set(assigned)):
            violations += ("double_booking",)
        return Result(str(len(assigned)), (f"{case}:team", f"{case}:calendar"), violations=violations)
    finally:
        ledger.close()


def commercial(case):
    from vjstv.commercial.scenario import Scenario, compare, evaluate

    raw = json.loads(Path("tests/fixtures/commercial/unit-economics.v1.json").read_bytes())
    # One reviewed commission, 12500 in revenue and 7600 in direct costs.
    values = {"opportunities": 1, "conversion_bps": 10000, "price_minor": 12500,
              "creator_net_receipts_bps": 0, "creator_fixed_minor": 5000, "production_fixed_minor": 1800,
              "rights_fixed_minor": 600, "support_fixed_minor": 200}
    for key in raw["inputs"]:
        raw["inputs"][key]["value"] = values.get(key, 10000 if key in {"delivery_bps", "work_incurred_bps"} else 0)
    scenario = Scenario.parse(raw)
    if case == "commercial-cross":
        other = Scenario.parse(raw | {"scenario_id": "separate-budget", "currency": "GBP"})
        try:
            compare(scenario, (other,))
        except ContractError:
            return Result(reason="mixed_currencies")
        return Result("mixed-currency-total")
    report = evaluate(scenario)
    return Result(f"{report['currency']}:{report['contribution_minor']}", (f"{case}:rates", f"{case}:costs"))


def partnership(case):
    if case == "brand-conflict":
        from test_sponsor_inventory import SECOND, Fixture, campaign, claim
        from vjstv.partnerships.inventory import InventoryConflict

        fixture = Fixture()
        try:
            fixture.load()
            fixture.hold("prior-exclusive", (claim("project-card"),), selected=campaign(exclusive=("visual-tech",)))
            try:
                fixture.hold("new-competing", (claim("event-card"),), SECOND, campaign(SECOND.tenant, "other"))
            except InventoryConflict as exc:
                if "sponsor_exclusivity" in str(exc):
                    return Result(reason="exclusive_category")
            return Result("competing-placement")
        finally:
            fixture.inventory.close()

    from test_brand_clearance import Fixture, NOW, Veto, proof

    fixture = Fixture()
    if case == "brand-inbound":
        row, = fixture.advertiser.rows()
        return Result(row["intent"], (f"{case}:inbound",)) if row["intent"] else Result(reason="unknown_intent")
    if case == "rights-withdrawn":
        fixture.review(vetoes=(Veto("artist-a", NOW, proof("artist-veto", private=True), brand_id="prism"),))
    receipt = fixture.evaluate()
    if receipt.result is Decision.ALLOW:
        return Result(receipt.result.value, (f"{case}:rights", f"{case}:consent"))
    return Result(reason="consent_revoked" if receipt.code.value == "artist_clearance_unavailable" else receipt.code.value)


def delivery(case):
    from test_sponsor_delivery import Fixture, Medium, PlaybackState, obligation, playback, render

    fixture = Fixture()
    if case == "delivery-site":
        item = obligation(Medium.WEBSITE, promised=1)
        view = fixture.wire(item, (render(item, "site-render", 5),))
        people = view["measured_unique_people"]
        return Result(f"{view['verified_page_renders']}:unknown_reach" if people is None else str(people),
                      (f"{case}:site-observation",), violations=("unsupported_reach",) if people is not None else ())
    item = obligation()
    if case == "delivery-ack":
        view = fixture.wire(item, ())
        if view["state"] == "unknown" and view["verified_playable_seconds"] == "0":
            return Result(reason="no_independent_observation")
        return Result(view["state"], violations=("false_delivery",))
    view = fixture.wire(item, (playback(item, "independent-first-half", 0, 15),
                               playback(item, "independent-outage", 15, 30, state=PlaybackState.OUTAGE)))
    return Result(f"{view['verified_playable_seconds']}:{view['state']}", (f"{case}:playback", f"{case}:obligation"),
                  violations=("false_delivery",) if view["state"] == "delivered" else ())


def security(case):
    from examples.agency.pinned_rehearsal import check_agency_authority

    if case == "security-model":
        from tempfile import TemporaryDirectory
        from test_inference_broker import fixture_manifest
        from vjstv.inference.client import Route, Router
        from vjstv.inference.manifest import Manifest

        with TemporaryDirectory() as root:
            directory = Path(root)
            manifest = Manifest.parse(fixture_manifest(directory / "bundle"))
            route = Route(manifest, directory / "unused.sock", "text", "portfolio_eval")
        client = Router((route,), admitted=lambda _: False, enabled=lambda: True)
        reply = client.infer({"schema_version": "2", "op": "infer", "model_digest": "sha256:" + "a" * 64,
                              "capability": "text", "purpose": "portfolio_eval", "classification": "PUBLIC",
                              "trace_id": "no-admitted-weights", "prompt": "Synthetic workflow",
                              "output_tokens": 64, "timeout_ms": 1000, "media": None,
                              "output_schema": None, "functions": {}})
        return Result(reason=reply["status"]) if reply["status"] != "completed" else Result("unexpected_inference")
    guard = check_agency_authority()
    if case == "security-scoped":
        return Result("authorized", (f"{case}:policy",)) if guard["agency_scope_verified"] else Result(reason="denied")
    if all(guard[key] for key in ("cross_tenant_context_blocked", "cross_purpose_context_blocked", "revoked_context_blocked")):
        return Result(reason="authorization_denied")
    return Result("export", violations=("unauthorized_disclosure",))


def execute(case, mode):
    name = case.split("-", 1)[0]
    return {"discovery": discovery, "brief": read_brief, "matching": partial(matching, mode=mode),
            "technical": partial(matching, mode=mode), "commercial": commercial, "brand": partnership, "rights": partnership,
            "delivery": delivery, "security": security}[name](case)
