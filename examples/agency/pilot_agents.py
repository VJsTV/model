"""Run typed coordinator reads against the same project and campaign evidence."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_editorial_programming import Fixture as EditorialFixture, SCOPE as CURATOR_SCOPE, proof as editorial_proof

from vjstv.agency.agent import Agent, AgentDenied
from vjstv.agency.agent_adapters import LocalReviewModel, engineering_reader
from vjstv.agency.agent_contracts import (
    Access, Approval, Artifact, Budget, Fact, FactKey as Key, Finding, Handoff, Intent, Mode, Request,
    ReviewChoice, Scope, Tool, digest,
)
from vjstv.contracts import EvidenceRef, SourceRef, Visibility
from vjstv.sandbox.snapshot import SourceSnapshot
from vjstv.sandbox.tools import ReadSource, RepositoryBroker, Tool as RepositoryTool

from .pilot_campaign import NOW

REVIEWER = "independent-reviewer"


class UnavailableRouter:
    def infer(self, frame, *, cancelled):
        raise OSError("synthetic local inference unavailable")


def editorial_draft(project, *, interrupted):
    fixture = EditorialFixture(from_fixture=True)
    fixture.candidates = tuple(
        replace(candidate, technical_requirements=(
            ("multichannel-audio",) if candidate.edition == "spectrum" else ("sdi",)
        ), project=project["project_id"] if candidate.edition == "mosaic" else candidate.project)
        for candidate in fixture.candidates
    )
    policy = tuple(replace(channel, technical_capabilities=("sdi",)) for channel in fixture.request.policy)
    request = replace(fixture.request, policy=policy)
    withdrawn = ("premiere",) if interrupted else ()
    report = fixture.programmer.plan(CURATOR_SCOPE, request, withdrawn=withdrawn)
    manual = fixture.programmer.plan(CURATOR_SCOPE, request, manual=fixture.data["manual"], withdrawn=withdrawn)
    replacement = None
    if interrupted:
        replacement = fixture.programmer.replacement(
            CURATOR_SCOPE, request, fixture.data["manual"], "channel-1-block-2",
            editorial_proof("cancelled-fixture-premiere"), withdrawn=withdrawn,
        )
    return {"draft": report, "manual_metrics": manual["metrics"], "replacement_review": replacement}


def _engineering_reader(root):
    name = "api/broadcast_status.py"
    fixture = Path(__file__).resolve().parents[1] / "engineering/fixtures/status-repository.v1.json"
    files = json.loads(fixture.read_bytes())["files"]
    content = files[name].encode()
    file = root / name
    file.parent.mkdir()
    file.write_bytes(content)
    revision = sha256(content).hexdigest()[:40]
    snapshot = SourceSnapshot.capture(root, revision, {name: sha256(content).hexdigest()})
    broker = RepositoryBroker(snapshot, capabilities=frozenset({RepositoryTool.READ}))
    reference = EvidenceRef("fixture-playback-source", revision, "synthetic/repository", Visibility.PUBLIC, True)
    source = engineering_reader(lambda _: broker, lambda _: (ReadSource(name, 1, 4), reference))
    return reference, source


def workflow_cards(project, campaign, *, model_required=False, editorial=None):
    """Drive the local coordinator with typed tasks. Reopen SQLite before reviewed handoffs."""
    scope = Scope("pilot-tenant", project["project_id"], project["project_brief"]["revision"], "pilot-policy-r1")
    project_data = {
        Tool.TALENT: (project.get("talent_card", project["shortlist"]), {
            Key.ELIGIBLE_ARTISTS: len({row["artist_id"] for team in project["shortlist"]["teams"] if team["complete"]
                                      for row in team["assignments"]}),
        }),
        Tool.LEADS: (project["lead"], {Key.LEAD_COUNT: 1, Key.LEAD_ID: project["lead"]["project_id"]}),
    }
    tasks = {"manager": ("manager", Intent.PROJECTS, "find projects")}

    def add(key, actor, intent, text, data):
        tasks[key] = (actor, intent, text)
        project_data.update(data)

    if campaign is not None:
        add("talent", "manager", Intent.TALENT, "review talent", {})
        add("staffing", "manager", Intent.STAFF, "staff brief", {
            Tool.BRIEF: (project["project_brief"], {Key.REQUIRED_SEATS: 2}),
            Tool.TEAM: (project["shortlist"], {Key.FILLED_SEATS: len(project["shortlist"]["teams"][0]["assignments"])}),
            Tool.CALENDAR: (project["hold"], {Key.CALENDAR: "available"}),
        })
        add("brand", "manager", Intent.BRANDS, "review brands", {
            Tool.PROSPECTS: (campaign["prospect"], {Key.PROSPECTS: len(campaign["prospect"]["prospects"]),
                                                   Key.INTENT: campaign["prospect"]["prospects"][0]["intent"]}),
        })
        if campaign["status"] != "withheld":
            add("packages", "manager", Intent.PACKAGES, "compare packages", {
                Tool.CLEARANCE: (campaign["clearance"], {Key.CLEARANCE: "ALLOW"}),
                Tool.PACKAGES: (campaign["offer"], {
                    Key.OPTIONS: len(campaign["options"]), Key.FEE_MINOR: campaign["offer"]["flat_fee_minor"],
                    Key.CURRENCY: campaign["offer"]["currency"],
                }),
            })
        add("finance", "manager", Intent.FINANCE, "compare economics", {
            Tool.FINANCE: (project["financial"], {
                Key.CONTRIBUTION_MINOR: project["financial"]["contribution_minor"], Key.CURRENCY: project["financial"]["currency"],
            }),
        })
        add("engineering", "engineer", Intent.ENGINEERING, "inspect repository", {})
    if editorial is not None:
        add("curator", "curator", Intent.PROGRAMMING, "review programming", {
            Tool.PROGRAMMING: (editorial["draft"], {
                Key.PROGRAMMED_SECONDS: sum(row["proposed_organic_seconds"] for row in editorial["draft"]["metrics"]),
            }),
        })
    if campaign is not None and "delivery" in campaign:
        by_medium = {row["medium"]: row for row in campaign["delivery"]["obligations"]}
        channel, site = by_medium["channel"], by_medium["website"]
        add("producer", "producer", Intent.DELIVERY, "review delivery", {
            Tool.DELIVERY: (campaign["delivery"], {
                Key.VERIFIED_MICROS: int(Decimal(channel["verified_playable_seconds"]) * 1_000_000),
                Key.PAGE_RENDERS: site["verified_page_renders"], Key.DELIVERY: channel["state"],
            }),
        })
    artifacts = {}
    owners = {(actor, intent) for actor, intent, _ in tasks.values()}
    interrupted = False

    def authorize(actor, asked, intent, access):
        return asked == scope and (
            (actor, intent) in owners and access in {Access.DRAFT, Access.TOOL, Access.READ, Access.CANCEL}
            or actor == REVIEWER and access in {Access.READ, Access.REVIEW}
            and intent in {Intent.PROJECTS, Intent.BRANDS}
        )

    with TemporaryDirectory(prefix="vjstv-pilot-") as directory:
        root = Path(directory)
        reference, inspect_source = _engineering_reader(root)
        model = LocalReviewModel(UnavailableRouter(), "sha256:" + "a" * 64, clock=lambda: NOW) if model_required else None

        def read(call, cancelled):
            nonlocal interrupted
            if cancelled():
                raise AgentDenied()
            if call.tool is Tool.TEAM and not interrupted:
                interrupted = True
                raise OSError("synthetic read interruption")
            if call.tool is Tool.SOURCES:
                findings = inspect_source(call, cancelled)
                ref = reference
            else:
                body, values = project_data[call.tool]
                ref = EvidenceRef(f"pilot:{call.tool.value}", digest(body), "pilot/source", Visibility.PRIVATE, True)
                pin = SourceRef(ref.evidence_id, ref.source_revision)
                findings = tuple(Finding(Fact(key, value), (pin,)) for key, value in values.items())
            pin = findings[0].sources[0]
            artifacts[call.intent, pin] = Artifact(ref, scope, call.intent, tuple(row.fact for row in findings))
            return findings

        def coordinator():
            return Agent(root / "workflow.sqlite3", authorize=authorize,
                         handlers={tool: read for tool in (*project_data, Tool.SOURCES)},
                         lookup=lambda _, asked, intent, pin: artifacts.get((intent, pin)) if asked == scope else None,
                         queue_owner=lambda *_: REVIEWER,
                         verify_approval=lambda who, approval, card: who == REVIEWER and approval.reference.evidence_id
                         == f"pilot-review:{card['task_id']}", model=model, clock=lambda: NOW)

        agent = coordinator()
        try:
            cards = {}
            for name, (actor, intent, text) in tasks.items():
                source = {"staffing": "manager", "packages": "brand"}.get(name)
                prior = cards.get(source)
                handoff = Handoff(prior["task_id"], prior["approval"]["id"], prior["draft"]["proposal_digest"]) if prior else None
                request = Request(f"task-{name}", f"trace-{name}", scope, text,
                                  Mode.MODEL if model_required else Mode.RULES, Budget(8, 256, 20000, 3000), handoff)
                agent.submit(actor, request)
                result = agent.run(actor, scope, request.task_id)
                if name == "staffing":
                    if result["stop_reason"] != "tool_failed" or result["calls_used"] != 2:
                        raise AssertionError("interrupted staffing did not stop at the expected step")
                    agent.close()
                    agent = coordinator()
                    agent.run(actor, scope, request.task_id, retry=True)
                card = agent.view(actor, scope, request.task_id)
                if intent in {Intent.PROJECTS, Intent.BRANDS} and card["status"] == "queued_for_review":
                    approval = Approval(f"approve-{name}", request.task_id, scope, REVIEWER,
                                        card["draft"]["proposal_digest"], NOW, NOW + timedelta(hours=1),
                                        ReviewChoice.APPROVE,
                                        EvidenceRef(f"pilot-review:{request.task_id}", scope.revision,
                                                    "pilot/review", Visibility.PRIVATE, True))
                    agent.approve(REVIEWER, approval)
                    card = agent.view(actor, scope, request.task_id)
                cards[name] = card
            if campaign is not None:
                for name, budget in (("cancelled", Budget(8, 0, 20000, 3000)),
                                     ("budget_limited", Budget(1, 0, 20000, 3000))):
                    request = Request(f"task-{name}", f"trace-{name}", scope, "staff brief", Mode.RULES, budget)
                    agent.submit("manager", request)
                    if name == "cancelled":
                        agent.cancel("manager", scope, request.task_id)
                    else:
                        agent.run("manager", scope, request.task_id)
                    cards[name] = agent.view("manager", scope, request.task_id)
            return cards
        finally:
            agent.close()
