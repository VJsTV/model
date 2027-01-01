"""Validate the public pilot outputs independently of the workflow's writes."""

import json
from pathlib import Path


def check(results, expected_path):
    expected = json.loads(Path(expected_path).read_bytes())
    if expected["schema_version"] != "1":
        raise ValueError("unsupported pilot expected results")
    if len({row["project_id"] for row in results}) != 1:
        raise AssertionError("variants do not identify the same project")
    for row in results:
        key = row["variant"]
        if row["external_actions"] or not row["offline"]:
            raise AssertionError("a pilot action escaped the offline workflow")
        observed = {name: row[name] for name in ("project_status", "campaign_status", "reason")
                    if row.get(name) is not None}
        outward = row["external_reports"]
        if key == "revoked_consent":
            observed["unrelated_lead"] = row["role_views"]["talent_manager"]["unrelated_opportunity_after_veto"]["status"]
            if outward["sponsor"] is not None:
                raise AssertionError("the revoked sponsor got delivery evidence")
        if key in {"baseline", "partial_broadcast"}:
            sponsor, client = outward["sponsor"], outward["client"]
            sections = {item["medium"]: item for item in sponsor["delivery"]["obligations"]}
            broadcast = sections["channel"]
            observed |= {"playback_seconds": broadcast["verified_playable_seconds"], "placement_state": broadcast["state"]}
            if (sections["website"]["verified_page_renders"] != 1 or any(
                    item["measured_unique_people"] is not None or not item["citations"] for item in sections.values())):
                raise AssertionError("invalid delivery measures")
            if {item["disclosure"] for item in sponsor["offer"]["deliverables"]} != {"sponsored", "paid_partnership"}:
                raise AssertionError("missing public disclosure")
            if sum(team["complete"] for team in row["role_views"]["creative_team_matching"]["teams"]) < 2:
                raise AssertionError("the shortlist lacks a feasible alternative")
            if len(client["accepted_deliverables"]) != 4 or client["project_id"] != row["project_id"]:
                raise AssertionError("the client report does not match the accepted project")
            private = row["role_views"]["commercial_analyst"]
            amounts = private["project"]["totals"][0]
            ledger = {"currency": amounts["currency"], "client_total_minor": client["estimated_total"][0]["minor_units"],
                      "artist_total_net_minor": amounts["artist_net_minor"],
                      "project_contribution_minor": amounts["contribution_minor"],
                      "sponsor_fee_minor": sponsor["offer"]["flat_fee_minor"],
                      "sponsor_contribution_minor": private["sponsorship"]["contribution_minor"]}
            if ledger != expected["budget"]:
                raise AssertionError(f"financial reconciliation disagrees with base assumptions: {ledger}")
            if row["agent_views"]["manager"]["draft"]["scope"]["resource"] != row["project_id"]:
                raise AssertionError("agent review is unbound from pilot")
            cards = row["agent_views"]
            if (cards["staffing"]["calls_used"] != 4 or cards["staffing"]["draft"]["handoff"]["proposal_digest"]
                    != cards["manager"]["draft"]["proposal_digest"]
                    or cards["packages"]["draft"]["handoff"]["approval_id"] != cards["brand"]["approval"]["id"]
                    or cards["cancelled"]["status"] != "cancelled"
                    or cards["budget_limited"]["stop_reason"] != "execution_budget_exhausted"):
                raise AssertionError("coordinator replay did not preserve handoff or recovery controls")
            editorial = row["role_views"]["broadcasting_intelligence"]
            if (len(editorial["draft"]["metrics"]) != 3 or not any(
                block["status"] == "reserved_sponsorship" and block["edition"] is None
                for block in editorial["draft"]["blocks"]
            )):
                raise AssertionError("editorial planning did not preserve the separate paid placement")
            if key == "partial_broadcast":
                fallback = editorial["replacement_review"]
                if fallback is None or fallback["status"] != "replacement_for_human_review":
                    raise AssertionError("interruption did not produce a reviewed editorial alternative")
        if outward is not None and any(term in json.dumps(outward) for term in
                                       ("artist_net_minor", "agency_commission_minor", "contribution_minor", "fixture/private")):
            raise AssertionError("internal figures leaked into a client or sponsor report")
        if observed != expected["variants"][key]:
            raise AssertionError(f"{key} expected different decisions: {observed}")
