"""Compose a local readiness scorecard from the current freeze and fixture replays."""
from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path

from evals.qualification.domain_suite import run


def aggregate(kind, report):
    if kind == "operations":
        if not report or any(row["schema_version"] != "1" or row["offline"] is not True for row in report):
            raise ValueError("operations requires a version 1 offline replay receipt")
        return {"variants": {
            row["variant"]: {
                "project_status": row["project_status"],
                "campaign_status": row.get("campaign_status"),
                "delivery_status": ((row.get("external_reports") or {}).get("sponsor") or {})
                .get("delivery", {}).get("state"),
                "hold_reason": row.get("reason"),
                "external_actions": row["external_actions"],
            }
            for row in report
        }}
    if report["schema_version"] != "1":
        raise ValueError(f"{kind} requires a version 1 replay receipt")
    if kind == "agency":
        return {
            "code_revision": report["code_revision"],
            "freeze": report["fixture_freeze"],
            "scores": {name: lane["core_evaluation"]["score"] for name, lane in report["lanes"].items()
                       if "core_evaluation" in lane},
            "fixture_worker": report["fixture_inference"],
        }
    if kind == "matching":
        return {
            "judgments_sha256": report["judgment_bundle_sha256"],
            "scores": {name: lane["summary"] for name, lane in report["results"].items()},
        }
    if kind == "engineering":
        return {"fixture_digest": report["fixture_digest"], "scores": report["metrics"]}
    if kind == "outcomes":
        return {
            run_id: {key: report[run_id][key] for key in ("dataset_digest", "coverage", "holdout_labels",
                                                         "review_reason_counts", "release_decision")}
            for run_id in ("initial", "after_withdrawal")
        }
    if kind == "av_retrieval":
        return {
            "fixture_digest": report["fixture_digest"],
            "scores": {name: {key: value for key, value in lane.items() if key != "cases"}
                       for name, lane in report["runs"].items()},
        }
    return {
        "suite_sha256": report["suite_sha256"],
        "candidates": [
            {key: candidate[key] for key in ("id", "modality", "state")}
            for candidate in report["candidates"]
        ],
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true", help="measure the text evidence fixtures locally")
    kinds = ("agency", "matching", "engineering", "outcomes", "av_retrieval", "av_analysis", "operations")
    for kind in kinds:
        parser.add_argument(f"--{kind.replace('_', '-')}", type=Path)
    args = parser.parse_args()
    checks = {}
    for kind in kinds:
        path = getattr(args, kind)
        if path is None:
            checks[kind] = {"status": "NOT_EXECUTED"}
            continue
        data = path.read_bytes()
        checks[kind] = {"status": "SYNTHETIC_REPLAY", "receipt_sha256": hashlib.sha256(data).hexdigest(),
                        **aggregate(kind, json.loads(data))}
    domain_report = run(measured=args.measure)
    for lane in domain_report["lanes"].values():
        lane.pop("cases", None)
    print(json.dumps({
        "schema_version": "1",
        "scope": "synthetic_local_readiness",
        "domain_evidence": domain_report,
        "supplemental_checks": checks,
        "native_neural": {"status": "NOT_EXECUTED", "capabilities_enabled": []},
        "promotion": {"status": "BLOCKED", "required": [
            "authorized_license_reviewed_model_tokenizer_and_runtime",
            "independently_reviewed_blind_real_world_cases",
            "measured_target_hardware_latency_throughput_memory_and_capacity",
            "release_specific_signed_approval_and_owner_verified_rollback_authority",
        ]},
    }, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
