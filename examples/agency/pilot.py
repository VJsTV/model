"""Run the single-project agency pilot with synthetic, reviewed evidence."""

from argparse import ArgumentParser

import json
from pathlib import Path
import sys

from vjstv.agency.agent_contracts import Role

from . import pilot_campaign, pilot_project
from .pilot_checks import check
from .pilot_agents import editorial_draft, workflow_cards

ROOT = Path(__file__).parent
VARIANTS = ("baseline", "changed_date", "revoked_consent", "unavailable_model",
            "contradictory_evidence", "partial_broadcast")


def run(variant):
    fixture = json.loads((ROOT / "pilot-input.v1.json").read_bytes())
    if fixture["schema_version"] != "1":
        raise ValueError("unsupported pilot fixture")
    manager_card = None

    def prepare_campaign(project, scenario, execute_project):
        nonlocal manager_card
        manager_card = workflow_cards(project, None, model_required=False)["manager"]
        if manager_card["status"] != "reviewed_draft":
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
    editorial = editorial_draft(project, interrupted=variant == "partial_broadcast")
    cards = workflow_cards(project, campaign, editorial=editorial)
    if cards["manager"]["draft"]["proposal_digest"] != manager_card["draft"]["proposal_digest"]:
        raise AssertionError("recommendation drifted between pilot preparation and reporting")
    unrelated = pilot_project.recheck_unrelated_opportunity(fixture, project["artist_id"]) if variant == "revoked_consent" else None
    return output | {
        "campaign_status": campaign["status"],
        "reason": campaign.get("reason"),
        "agent_views": cards,
        "role_views": {
            Role.BROADCAST: editorial,
            Role.TALENT: {"artist_id": project["artist_id"], "unrelated_opportunity_after_veto": unrelated,
                          "lead": project["lead"], "portfolio": project["talent_card"]["fields"]["portfolio"],
                          "settlement": next(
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
                             "sponsor": {"offer": campaign["offer"], "delivery": campaign["sponsor_summary"]}
                             if "sponsor_summary" in campaign else None},
    }


def recipient_view(report, role):
    """Select a fixture projection. Production callers still need the owning service grants."""
    header = {key: report[key] for key in ("schema_version", "variant", "project_id", "project_status")}
    if role == "manager":
        sections = {key: value for key, value in report.get("agent_views", {}).items() if key != "engineering"}
        body = {"agent_reviews": sections, "work": report.get("role_views"), "approvals": report.get("review_record")}
    elif role == "artist":
        body = report.get("role_views", {}).get(Role.TALENT)
    elif role in {"client", "sponsor"}:
        body = (report["external_reports"] or {}).get(role)
    else:
        raise ValueError("unknown fixture report view")
    return {**header, "view": role, "report": body}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=(*VARIANTS, "all"), default="all")
    parser.add_argument("--view", choices=("all", "manager", "artist", "client", "sponsor"), default="all")
    args = parser.parse_args()
    attempts = 0

    def block_external_actions(event, _):
        nonlocal attempts
        if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.posix_spawn", "os.exec"}:
            attempts += 1
            raise PermissionError("offline rehearsal cannot open sockets or run commands")

    sys.addaudithook(block_external_actions)
    results = [run(variant) for variant in (VARIANTS if args.variant == "all" else (args.variant,))]
    if attempts:
        raise AssertionError("an external action was attempted during rehearsal")
    check(results, ROOT / "pilot-expected.v1.json")
    if args.view != "all":
        results = [recipient_view(row, args.view) for row in results]
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
