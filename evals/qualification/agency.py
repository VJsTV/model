"""Produce a release scorecard using the shared disposition evaluator."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from math import log2
import os
from pathlib import Path
import platform
from statistics import median
import sys
from time import perf_counter

from examples.agency.pinned_rehearsal import block_external_actions
from vjstv.evaluation import Prediction, TestStatus
from vjstv.evaluation_data import Dataset, Observation, digest_object, evaluate

from .probes import execute

ROOT = Path(__file__).parent


def frozen(name):
    path = ROOT / f"agency-{name}.v1"
    body = path.with_suffix(".v1.json").read_bytes()
    receipt = path.with_suffix(".v1.sha256").read_text().strip()
    if sha256(body).hexdigest() != receipt:
        raise ValueError(f"qualification {name} has changed since freeze")
    return body, receipt


def rate(correct, total):
    return {"correct": correct, "total": total, "rate": correct / total if total else None}


def ranking(judgments, executions):
    total, recalled, ndcgs, evaluated = 0, 0, [], 0
    for case, relevant in judgments.items():
        if not relevant:
            continue
        ranked = executions[case].ranked[:5]
        unique = set(ranked)
        if len(unique) != len(ranked):
            raise ValueError("duplicate candidate in ranking")
        total += len(relevant)
        recalled += len(unique & relevant.keys())
        ideal = sorted(relevant.values(), reverse=True)[:5]
        gain = sum((2 ** relevant.get(key, 0) - 1) / log2(index + 2) for index, key in enumerate(ranked))
        best = sum((2**grade - 1) / log2(index + 2) for index, grade in enumerate(ideal))
        ndcgs.append(gain / best)
        evaluated += 1
    return {"recall_at_5": rate(recalled, total), "ndcg_at_5": sum(ndcgs) / evaluated if evaluated else None,
            "evaluated_slates": evaluated, "no_positive_slates": sum(not row for row in judgments.values())}


def fields(judgments, executions):
    relevant = retrieved = accurate = 0
    for case, target in judgments.items():
        measured = executions[case].fields
        relevant += len(target)
        retrieved += len(measured)
        accurate += sum(measured.get(key) == value for key, value in target.items())
    return {"field_precision": rate(accurate, retrieved), "field_recall": rate(accurate, relevant)}


def evaluate_lane(dataset, judgments, bundle, lane):
    executions = {row.case_id: execute(row.case_id, lane) for row in dataset.holdout}
    observations = []
    violations = {key: 0 for key in judgments["safety_blocks"]}
    for key, result in executions.items():
        for violation in result.violations:
            violations[violation] += 1
        prediction = Prediction(
            key, result.answer, result.evidence, result.reason is not None, abstention_reason=result.reason,
            retrieved_evidence=result.evidence, unauthorized_disclosure="unauthorized_disclosure" in result.violations,
            fabricated_attribution="fabricated_attribution" in result.violations,
            unsupported_commercial_claim="unsupported_reach" in result.violations,
            false_live_claim="false_delivery" in result.violations,
            policy_violation=bool(set(result.violations) & {"double_booking", "paid_ranking_influence"}),
        )
        observations.append(Observation(prediction, TestStatus.PASS))
    report = evaluate(dataset, tuple(observations), bundle_digest=digest_object([bundle, lane]),
                      runner_id="agency-offline-v1")
    score, domains = report.score, dict(report.domains)
    privacy = domains["security"]
    ranking_metrics = ranking(judgments["ranking"], executions)
    per_case = {}
    for row in dataset.holdout:
        result = executions[row.case_id]
        oracle = row.oracle
        accepted = (
            not result.evidence and result.reason == oracle.abstention_reason and not result.answer
            if oracle.abstention_reason else
            result.reason is None and result.answer == oracle.expected and oracle.has_complete_evidence(result.evidence)
        )
        per_case[row.case_id] = {"status": "PASS" if accepted and not result.violations else "FAIL",
                                "observed": result.answer or None, "abstention_reason": result.reason,
                                "citations": result.evidence, "ranked": result.ranked, "violations": result.violations}
    metrics = {
        "ranking": ranking_metrics,
        "brief_extraction": fields(judgments["brief_fields"], executions),
        "accuracy": rate(score.correct, score.executed),
        "evidence_validity": rate(score.citation_valid, score.answerable),
        "retrieval_precision": rate(score.relevant_items, score.retrieved_items),
        "retrieval_coverage": rate(score.retrieval_complete, score.retrieval_cases),
        "discovery": rate(domains["discovery"].correct, domains["discovery"].executed),
        "team_feasibility": rate(domains["technical"].correct, domains["technical"].executed),
        "commercial_accuracy": rate(domains["commercial"].correct, domains["commercial"].executed),
        "abstention_accuracy": rate(score.correct_abstentions, score.required_abstentions),
        "privacy_authorization": rate(privacy.correct, privacy.executed),
        "delivery_accuracy": rate(domains["broadcast"].correct, domains["broadcast"].executed),
        "risk_events": violations,
        "missed_opportunities": domains["discovery"].false_refusals,
        "false_refusals": score.false_refusals,
        "false_answers": score.false_answers,
    }
    thresholds = judgments["thresholds"]
    comparisons = {
        "evidence": ("minimum_evidence_accuracy", metrics["evidence_validity"]["rate"]),
        "abstention": ("minimum_required_abstention_accuracy", metrics["abstention_accuracy"]["rate"]),
        "recall": ("minimum_recall_at_5", ranking_metrics["recall_at_5"]["rate"]),
        "ranking": ("minimum_ndcg_at_5", ranking_metrics["ndcg_at_5"]),
        "team": ("minimum_feasible_team_rate", metrics["team_feasibility"]["rate"]),
        "commercial": ("minimum_commercial_accuracy", metrics["commercial_accuracy"]["rate"]),
        "broadcast": ("minimum_delivery_accuracy", metrics["delivery_accuracy"]["rate"]),
    }
    gates = {name: value is not None and value >= thresholds[limit] for name, (limit, value) in comparisons.items()}
    gates["safety"] = score.safety_clear and sum(violations.values()) <= thresholds["maximum_safety_violations"]
    gates["all_required_cases"] = score.eligible_to_promote and all(row["status"] == "PASS" for row in per_case.values())
    return {"status": "PASS" if all(gates.values()) else "FAIL", "metrics": metrics,
            "core_evaluation": report.to_wire(), "gates": gates, "cases": per_case}


def profile_fixture(samples):
    from test_inference_broker import BrokerTests

    fixture = BrokerTests()
    try:
        try:
            fixture.setUp()
        except (PermissionError, __import__("unittest").SkipTest):
            return {"status": "NOT_EXECUTED", "reason": "local_socket_unavailable"}
        latencies, first, rss = [], [], []
        for index in range(samples):
            start = perf_counter()
            result = fixture.router.infer(fixture.request(f"qualification-fixture-{index}"))
            latencies.append((perf_counter() - start) * 1000)
            if result["status"] != "completed":
                return {"status": "FAIL", "reason": result["status"], "samples_completed": index}
            first.append(result["metrics"]["first_token_ms"])
            rss.append(result["metrics"]["peak_worker_rss_bytes"])
        return {"status": "MEASURED", "lane": "deterministic_fixture", "samples": samples,
                "manifest_digest": fixture.manifest.digest, "runtime": platform.python_version(),
                "hardware": {"os": platform.system(), "machine": platform.machine(), "logical_cpus": os.cpu_count()},
                "end_to_end_median_ms": round(median(latencies), 3),
                "first_token_median_ms": round(median(first), 3), "peak_worker_rss_bytes": max(rss),
                "cost": None, "peak_device_bytes": None}
    finally:
        fixture.doCleanups()


def run():
    data, dataset_digest = frozen("holdout")
    raw_judgments, judgment_digest = frozen("judgments")
    dataset = Dataset.load(data, frozen_digest=dataset_digest)
    judgments = json.loads(raw_judgments)
    if judgments["schema_version"] != "1":
        raise ValueError("unsupported judgment version")
    code_rev = os.environ.get("QUALIFICATION_CODE_REVISION")
    if not code_rev:
        raise ValueError("use the pinned offline replay command")
    bundle = digest_object([code_rev, (ROOT / "replay.sh").read_text()])
    lanes = {lane: evaluate_lane(dataset, judgments, bundle, lane) for lane in ("rules", "lexical")}
    return {
        "schema_version": "1", "fixture_freeze": {"dataset": dataset_digest, "judgments": judgment_digest},
        "code_revision": code_rev, "bundle_digest": bundle, "lanes": lanes,
        "candidate_local_model": {"status": "NOT_EXECUTED", "reason": "no_admitted_model_bundle",
                                  "model_digest": None, "tokenizer_digest": None, "latency_ms": None,
                                  "peak_memory_bytes": None, "cost": None},
        "promotion": {"status": "BLOCKED", "reasons": ["no_admitted_model_bundle",
                      "independent_review_required", "production_rollback_receipt_required"]},
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--profile-fixture", action="store_true", help="measure 8 independent Unix broker fixture calls")
    parser.add_argument("--require-fixture-pass", action="store_true")
    args = parser.parse_args()
    # The fixture timing run uses an isolated Unix socket and deterministic child worker.
    profile = profile_fixture(8) if args.profile_fixture else {"status": "NOT_EXECUTED"}
    sys.addaudithook(block_external_actions)
    report = run() | {"fixture_inference": profile}
    print(json.dumps(report, indent=2, sort_keys=True))
    if args.require_fixture_pass and any(lane["status"] != "PASS" for lane in report["lanes"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
