"""Run the single-project agency pilot with synthetic, reviewed evidence."""

from argparse import ArgumentParser

import json
from pathlib import Path
import sys

from vjstv.agency.agent import Agent
from vjstv.agency.agent_contracts import Access, Artifact, Budget, Fact, FactKey as Key, Finding, Mode, Request, Role, Scope, Tool, digest
from vjstv.contracts import EvidenceRef, SourceRef, Visibility

from . import pilot_campaign, pilot_project
from .pilot_checks import check
from .pinned_rehearsal import block_external_actions

ROOT = Path(__file__).parent
VARIANTS = ("baseline", "changed_date", "revoked_consent", "unavailable_model",
            "contradictory_evidence", "partial_broadcast")


def workflow_cards(project, campaign, model_required):
    """Project the same admitted records to scoped roles through the coordinator."""
    now = pilot_campaign.NOW
    scope = Scope("pilot-tenant", project["project_id"], project["project_brief"]["revision"], "pilot-policy-r1")
    project_data = {
        Tool.TALENT: (project["shortlist"], {Key.ELIGIBLE_ARTISTS: 1}),
        Tool.LEADS: (project["lead"], {Key.LEAD_COUNT: 1, Key.LEAD_ID: project["lead"]["project_id"]}),
    }
    actors = {"manager": "find_projects"}
    tasks = [("manager", "find projects")]
    if campaign is not None and "delivery" in campaign:
        by_medium = {row["medium"]: row for row in campaign["delivery"]["obligations"]}
        channel, site = by_medium["channel"], by_medium["website"]
        project_data[Tool.DELIVERY] = (campaign["delivery"], {
            Key.VERIFIED_MICROS: int(channel["verified_playable_seconds"]) * 1_000_000,
            Key.PAGE_RENDERS: site["verified_page_renders"], Key.DELIVERY: channel["state"],
        })
        actors["producer"] = "review_delivery"
        tasks.append(("producer", "review delivery"))
    artifacts = {}

    def authorize(actor, asked, intent, access):
        return asked == scope and actors.get(actor) == intent and access in {Access.DRAFT, Access.TOOL, Access.READ}

    def read(call, cancelled):
        if cancelled():
            raise PermissionError("cancelled pilot card")
        body, values = project_data[call.tool]
        ref = EvidenceRef(f"pilot:{call.tool.value}", digest(body), "pilot/source", Visibility.PRIVATE, True)
        pin = SourceRef(ref.evidence_id, ref.source_revision)
        facts = tuple(Fact(key, value) for key, value in values.items())
        artifacts[call.intent, pin] = Artifact(ref, scope, call.intent, facts)
        return tuple(Finding(fact, (pin,)) for fact in facts)

    agent = Agent(authorize=authorize, handlers={tool: read for tool in project_data},
                  lookup=lambda _, asked, intent, pin: artifacts.get((intent, pin)) if asked == scope else None,
                  queue_owner=lambda *_: "independent-reviewer", verify_approval=lambda *_: False, clock=lambda: now)
    try:
        cards = {}
        for actor, text in tasks:
            request = Request(f"task-{actor}", f"trace-{actor}", scope, text,
                              Mode.MODEL if model_required else Mode.RULES, Budget(8, 256, 20000, 3000))
            agent.submit(actor, request)
            agent.run(actor, scope, request.task_id)
            cards[actor] = agent.view(actor, scope, request.task_id)
        return cards
    finally:
        agent.close()


def run(variant):
    fixture = json.loads((ROOT / "pilot-input.v1.json").read_bytes())
    if fixture["schema_version"] != "1":
        raise ValueError("unsupported pilot fixture")
    manager_card = None

    def prepare_campaign(project, scenario, execute_project):
        nonlocal manager_card
        manager_card = workflow_cards(project, None, model_required=False)["manager"]
        if manager_card["status"] != "queued_for_review":
            raise AssertionError("no cited project recommendation")
        return pilot_campaign.run(project, scenario, execute_project)

    lifecycle = pilot_project.run(fixture, variant, prepare_campaign)
    project, campaign = lifecycle if isinstance(lifecycle, tuple) else (lifecycle, None)
    output = {"schema_version": "1", "variant": variant, "offline": True, "project_id": project["project_id"],
              "project_status": project["stage"], "external_actions": 0}
    if variant == "unavailable_model":
        cards = workflow_cards(project, None, model_required=True)
        if cards["manager"]["stop_reason"] != "model_unavailable" or "draft" in cards["manager"]:
            raise AssertionError("unavailable model produced a review draft")
        return output | {"reason": cards["manager"]["stop_reason"], "agent_views": cards, "external_reports": None}
    if project["stage"] == "withheld":
        return output | {"reason": project["reason"], "review_record": project, "external_reports": None}
    cards = workflow_cards(project, campaign, model_required=False)
    if cards["manager"]["draft"]["proposal_digest"] != manager_card["draft"]["proposal_digest"]:
        raise AssertionError("recommendation drifted between pilot preparation and reporting")
    unrelated = pilot_project.recheck_unrelated_opportunity(fixture, project["artist_id"]) if variant == "revoked_consent" else None
    producer = None
    if "delivery" in campaign:
        allowed = {"medium", "state", "credited", "verified_playable_seconds", "verified_page_renders",
                   "measurable_impressions", "measured_unique_people", "citations"}
        producer = [dict((key, value) for key, value in row.items() if key in allowed)
                    for row in campaign["delivery"]["obligations"]]
    return output | {
        "campaign_status": campaign["status"],
        "reason": campaign.get("reason"),
        "agent_views": cards,
        "role_views": {
            Role.TALENT: {"artist_id": project["artist_id"], "unrelated_opportunity_after_veto": unrelated,
                          "lead": project["lead"], "settlement": next(
                              row for row in project["settlement"]["artists"] if row["artist"] == project["artist_id"])},
            Role.MATCHING: project["shortlist"],
            Role.COMMERCIAL: {"project": project["settlement"], "sponsorship": campaign["estimate"]},
            Role.SPONSORSHIP: {"clearance": campaign.get("after_veto", campaign["clearance"]),
                               "alternatives": campaign["options"]},
        },
        "review_record": {"project": project["project_approvals"], "proposal_digest": project["proposal_digest"],
                          "campaign": campaign["approved"], "calendar_hold": project["hold"],
                          "campaign_reconciliation": campaign.get("delivery")},
        "external_reports": {"client": project["report_client"],
                             "sponsor": {"offer": campaign["offer"], "observations": producer}
                             if producer is not None else None},
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=(*VARIANTS, "all"), default="all")
    args = parser.parse_args()
    sys.addaudithook(block_external_actions)
    results = [run(variant) for variant in (VARIANTS if args.variant == "all" else (args.variant,))]
    check(results, ROOT / "pilot-expected.v1.json")
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
