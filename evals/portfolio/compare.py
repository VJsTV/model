"""Shortlist measured local candidates evaluated on the same pinned holdout."""
from argparse import ArgumentParser
from collections import defaultdict
import json
from pathlib import Path
import re

from vjstv.inference.manifest import CAPABILITIES, ENGINES, number
from vjstv.inference.wire import decode

_VECTOR_ROLES = {"embedding", "audio_embedding", "rerank"}
_REPORT_LIMIT = 4 * 1024**2
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _qualifies(run, role, minimum_cases, pass_percent, max_wall_ms, max_ram_bytes, max_device_bytes):
    cases = [case for case in run["cases"] if case["capability"] == role and
             case.get("reason") != "fixture_only"]
    rankings = [ranking for ranking in run["ranking"] if ranking["capability"] == role]
    coverage = len(rankings) if role in _VECTOR_ROLES else len(cases)
    if coverage < minimum_cases or any(case["state"] != "measured" for case in cases):
        return False
    for case in cases:
        attempts = number(case["attempts"], 1, 20)
        passes = number(case["expected_outcomes"], 0, attempts)
        if case["statuses"] != {"completed": attempts} or passes * 100 < pass_percent * attempts:
            return False
        metrics = case["metrics"]
        if metrics["p95_wall_ms"] > max_wall_ms:
            return False
        if max_ram_bytes is not None:
            measured = metrics["peak_process_tree_rss_bytes"] or metrics["peak_worker_rss_bytes"]
            if measured is None or measured["max"] > max_ram_bytes:
                return False
        if max_device_bytes is not None and run["target"] != "cpu":
            measured = metrics["peak_device_bytes"]
            if measured is None or measured["max"] > max_device_bytes:
                return False
    for ranking in rankings:
        attempts = number(ranking["attempts"], 0, 20)
        passes = number(ranking["correct"], 0, attempts)
        if not attempts or passes * 100 < pass_percent * attempts:
            return False
    return True


def compare(reports, *, minimum_cases, pass_percent, max_wall_ms, max_ram_bytes=None, max_device_bytes=None):
    if not reports or len(reports) > 64:
        raise ValueError("invalid number of local reports")
    digest = reports[0]["case_digest"]
    if not _DIGEST.fullmatch(digest) or any(row["schema_version"] != "2" or row["case_digest"] != digest or
                                          row["suite"] != "pinned_holdout" for row in reports):
        raise ValueError("reports must share an independently pinned suite")
    candidates = []
    runs = [run for report in reports for run in report["runs"]
            if report["readiness"] == "preflight_passed" and run["state"] == "unqualified_measurement"
            and run["engine"] != "fixture" and run["fixture_padding"] is False]
    groups = sorted({(run["target"], run["context_limit"], run["timeout_ms"]) for run in runs})
    for target, context, timeout in groups:
        group = [run for run in runs if (run["target"], run["context_limit"], run["timeout_ms"])
                 == (target, context, timeout)]
        by_digest = defaultdict(list)
        for run in group:
            by_digest[run["model_digest"]].append(run)
        for role in sorted(CAPABILITIES):
            eligible = []
            for digest_rows in by_digest.values():
                run = digest_rows[0]
                weights = number(run["weight_bytes"], 1, 512 * 2**40)
                if (run["engine"] in ENGINES and role in ENGINES[run["engine"]][1]
                        and _DIGEST.fullmatch(run["model_digest"])
                        and all(row["weight_bytes"] == weights and _qualifies(
                            row, role, minimum_cases, pass_percent, max_wall_ms, max_ram_bytes, max_device_bytes)
                                for row in digest_rows)):
                    eligible.append(run)
            smallest = min(eligible, key=lambda run: (run["weight_bytes"], run["model_digest"]), default=None)
            candidates.append({"target": target, "context_limit": context, "timeout_ms": timeout, "role": role,
                               "state": "unqualified" if smallest is None else "candidate_for_independent_review",
                               "model_digest": None if smallest is None else smallest["model_digest"],
                               "weight_bytes": None if smallest is None else smallest["weight_bytes"]})
    return {"schema_version": "1", "case_digest": digest, "candidates": candidates,
            "state": "shortlisted" if any(item["model_digest"] for item in candidates) else "unqualified"}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--minimum-cases", type=int, default=2)
    parser.add_argument("--pass-percent", type=int, default=100)
    parser.add_argument("--max-wall-ms", type=int, required=True)
    parser.add_argument("--max-ram-bytes", type=int)
    parser.add_argument("--max-device-bytes", type=int)
    args = parser.parse_args()
    try:
        reports = []
        for path in args.reports:
            with path.open("rb") as file:
                reports.append(decode(file.read(_REPORT_LIMIT + 1), _REPORT_LIMIT))
        for value in (args.max_ram_bytes, args.max_device_bytes):
            if value is not None:
                number(value, 1, 2**50)
        report = compare(reports, minimum_cases=number(args.minimum_cases, 2, 128),
                         pass_percent=number(args.pass_percent, 1, 100),
                         max_wall_ms=number(args.max_wall_ms, 1, 120000), max_ram_bytes=args.max_ram_bytes,
                         max_device_bytes=args.max_device_bytes)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        parser.error("invalid limits or incompatible holdout reports")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["state"] == "shortlisted" else 2


if __name__ == "__main__":
    raise SystemExit(main())
