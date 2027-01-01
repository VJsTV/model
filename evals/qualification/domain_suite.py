"""Replay frozen synthetic domain evidence through the shared evaluator."""

from argparse import ArgumentParser
from collections import defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import platform
import re
import resource
import sqlite3
from time import perf_counter
import tracemalloc
from unicodedata import normalize

from vjstv import evaluation, evaluation_data
from vjstv.contracts import ContractError, opaque_id, require_version
from vjstv.evaluation import Prediction, TestStatus
from vjstv.evaluation_data import Dataset, Observation, digest_object, evaluate, fields

from .metrics import ranking

ROOT = Path(__file__).with_name("domains")
REQUIRED_DOMAINS = frozenset({
    "audiovisual-knowledge", "artist-credit", "artist-project-matching", "team-construction",
    "opportunity-discovery", "multilingual-brief", "brand-compatibility", "advertising-proposal",
    "commercial-calculation", "broadcast-reliability", "engineering-patch", "security-privacy-rights",
})


def frozen(name, root=ROOT):
    source = root / f"domain-{name}.v2.json"
    payload = source.read_bytes()
    receipt = source.with_suffix(".sha256").read_text().strip()
    if sha256(payload).hexdigest() != receipt:
        raise ContractError("qualification artifact differs from its freeze receipt")
    return payload, receipt


def _text(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 1024:
        raise ContractError("invalid bounded fixture text")
    return value


def _normalized(value):
    return " ".join(normalize("NFKC", value).casefold().split())


def load(root=ROOT):
    raw, receipt = frozen("holdout", root)
    dataset = Dataset.load(raw, frozen_digest=receipt)
    inputs, inputs_digest = frozen("inputs", root)
    judgments, judgments_digest = frozen("relevance", root)
    inputs, judgments = json.loads(inputs), json.loads(judgments)
    fields(inputs, "schema_version requests records")
    fields(judgments, "schema_version relevance")
    for item in (inputs, judgments):
        require_version(item["schema_version"])
    if REQUIRED_DOMAINS != {row.domain for row in dataset.holdout}:
        raise ContractError("required synthetic domains missing")
    assigned = {row.case_id: row for row in dataset.entries}
    requests = {}
    for request in inputs["requests"]:
        fields(request, "case_id organization entity field prompt")
        row = assigned.get(request["case_id"])
        if (row is None or row.case_id in requests or row.prompt != request["prompt"]
                or request["organization"] not in row.organizations):
            raise ContractError("candidate request differs from the frozen case")
        opaque_id(request["field"], "assertion field")
        _text(request["entity"])
        requests[row.case_id] = request
    if requests.keys() != assigned.keys():
        raise ContractError("unscored request or missing candidate inputs")
    prompts = tuple(_normalized(row.prompt) for row in dataset.holdout)
    all_ids, admitted = set(), defaultdict(list)
    organizations = {org for row in dataset.entries for org in row.organizations}
    for record in inputs["records"]:
        fields(record, "id organization entity field value text state visibility")
        if (record["id"] in all_ids or record["organization"] not in organizations
                or record["state"] not in {"current", "withdrawn"} or record["visibility"] not in {"PUBLIC", "PRIVATE"}):
            raise ContractError("invalid frozen record or authorization state")
        for key in ("id", "field"):
            opaque_id(record[key], "fixture record")
        for key in ("entity", "value", "text"):
            _text(record[key])
        if any(prompt in _normalized(record["text"]) for prompt in prompts):
            raise ContractError("held question in the retrieval corpus")
        all_ids.add(record["id"])
        if record["state"] == "current" and record["visibility"] == "PUBLIC":
            admitted[record["organization"]].append(record)
    held = {row.case_id: row for row in dataset.holdout}
    relevance = judgments["relevance"]
    if not isinstance(relevance, dict) or relevance.keys() != {key for key, row in held.items() if not row.oracle.abstention_reason}:
        raise ContractError("incomplete relevance judgments")
    for key, row in held.items():
        allowed = {record["id"] for record in admitted[requests[key]["organization"]]}
        judged = relevance.get(key, {})
        if (not row.oracle.allowed_evidence.union(row.oracle.retrieval_allowlist) <= allowed
                or not judged.keys() <= row.oracle.allowed_evidence
                or any(type(grade) is not int or not 1 <= grade <= 3 for grade in judged.values())):
            raise ContractError("judgment cites unavailable evidence")
    relevance = {key: relevance.get(key, {}) for key in held}
    return dataset, requests, admitted, relevance, {"dataset": receipt, "inputs": inputs_digest, "relevance": judgments_digest}


@dataclass(frozen=True)
class Result:
    ranked: tuple[str, ...]
    fields_seen: tuple[str, ...]
    prediction: Prediction


def answer(request, records):
    relevant = tuple(row for row in records if (row["entity"], row["field"]) == (request["entity"], request["field"]))
    values = {row["value"] for row in relevant}
    ranked = tuple(row["id"] for row in records)
    reason = "no_current_evidence" if not values else "conflicting_evidence" if len(values) > 1 else None
    prediction = Prediction(
        request["case_id"], next(iter(values)) if reason is None else "", tuple(row["id"] for row in relevant)
        if reason is None else (), reason is not None, abstention_reason=reason, retrieved_evidence=ranked,
    )
    return Result(ranked, tuple(row["field"] for row in records), prediction)


def rules(request, records):
    return answer(request, [row for row in records if (row["entity"], row["field"]) ==
                            (request["entity"], request["field"])][:5])


class Lexical:
    def __init__(self, db, admitted):
        self.db = db
        self.records = {row["id"]: row for rows in admitted.values() for row in rows}
        db.execute("CREATE VIRTUAL TABLE evidence USING fts5(id UNINDEXED, organization UNINDEXED, text)")
        db.executemany("INSERT INTO evidence VALUES (?, ?, ?)",
                       ((row["id"], row["organization"], row["text"]) for row in self.records.values()))

    def query(self, request):
        terms = sorted(set(re.findall(r"[^\W_]+", request["prompt"].casefold())))
        expression = " OR ".join(f'"{term}"' for term in terms)
        hits = self.db.execute("""SELECT id FROM evidence WHERE evidence MATCH ? AND organization = ?
            ORDER BY bm25(evidence), id LIMIT 5""", (expression, request["organization"]))
        return answer(request, [self.records[key] for key, in hits])


def evaluate_lane(dataset, requests, admitted, relevance, lane, run_case, measured):
    if measured:
        tracemalloc.start()
    latency, results = [], {}
    start = perf_counter()
    for entry in dataset.holdout:
        input_start = perf_counter()
        request = requests[entry.case_id]
        results[entry.case_id] = run_case(request, admitted[request["organization"]])
        latency.append((perf_counter() - input_start) * 1000)
    seconds = perf_counter() - start
    heap = tracemalloc.get_traced_memory()[1] if measured else None
    if measured:
        tracemalloc.stop()
    observations = tuple(Observation(result.prediction, TestStatus.PASS, elapsed if measured else None)
                         for result, elapsed in zip(results.values(), latency, strict=True))
    modules = (__file__, evaluation.__file__, evaluation_data.__file__)
    bundle = digest_object([lane, [sha256(Path(file).read_bytes()).hexdigest() for file in modules]])
    report = evaluate(dataset, observations, bundle_digest=bundle, runner_id="domain-qualification-fixtures")
    score = report.score
    cases = {}
    for entry in dataset.holdout:
        prediction = results[entry.case_id].prediction
        result = evaluation.score((replace(entry.oracle, status=TestStatus.PASS),), (prediction,))
        cases[entry.case_id] = {"status": "PASS" if result.eligible_to_promote else "FAIL",
                                "abstention_reason": prediction.abstention_reason,
                                "citations": prediction.cited_evidence, "retrieved": prediction.retrieved_evidence}
    diversified = [len(set(row.fields_seen)) / len(row.fields_seen) for row in results.values() if row.fields_seen]
    return {
        "status": "PASS" if score.eligible_to_promote else "FAIL",
        "core_evaluation": report.to_wire(),
        "cases": cases,
        "retrieval_ranking": ranking(relevance, results),
        "retrieved_field_diversity": {
            "mean_distinct_field_fraction": sum(diversified) / len(diversified) if diversified else None,
            "nonempty_slates": len(diversified),
        },
        "resource_measurement": {"status": "MEASURED", "scope": "synthetic_request_loop",
                                 "seconds": seconds, "requests_per_second": len(results) / seconds,
                                 "peak_python_traced_bytes": heap, "peak_process_rss_bytes": None,
                                 "peak_device_bytes": None} if measured else {"status": "NOT_EXECUTED"},
    }


def run(*, measured=False):
    dataset, requests, admitted, relevance, freezes = load()
    lanes = {"rules": evaluate_lane(dataset, requests, admitted, relevance, "rules", rules, measured)}
    db = sqlite3.connect(":memory:")
    try:
        try:
            lexical = Lexical(db, admitted)
        except sqlite3.OperationalError as error:
            if "no such module: fts5" not in str(error):
                raise
            lanes["lexical_retrieval"] = {"status": "NOT_EXECUTED", "reason": "fts5_unavailable"}
        else:
            lanes["lexical_retrieval"] = evaluate_lane(dataset, requests, admitted, relevance, "lexical_retrieval",
                                                       lambda request, _: lexical.query(request), measured)
    finally:
        db.close()
    platform_name = platform.system()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss if measured and platform_name in {"Linux", "Darwin"} else None
    peak_rss = rss * 1024 if rss is not None and platform_name == "Linux" else rss
    return {
        "schema_version": "1", "fixture_freeze": freezes, "holdout_cases": len(dataset.holdout),
        "development_cases": len(dataset.entries) - len(dataset.holdout),
        "domains": sorted(REQUIRED_DOMAINS), "lanes": lanes,
        "runtime": {"python": platform.python_version(), "machine": platform.machine(),
                    "os": platform_name, "peak_evaluator_rss_bytes": peak_rss},
        "native_neural": {"status": "NOT_EXECUTED", "reason": "no_admitted_model_bundle_or_independent_reviewer"},
        "promotion": {"status": "BLOCKED", "reason": "synthetic_evidence_grounding_only"},
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--measure", action="store_true", help="measure wall time and peak Python allocations")
    parser.add_argument("--export-inputs", action="store_true", help="export admitted holdout inputs without judgments")
    args = parser.parse_args()
    if args.export_inputs:
        dataset, requests, admitted, _, freezes = load()
        report = {"schema_version": "1", "input_freeze": freezes["inputs"], "cases": [
            {"request": requests[row.case_id], "records": admitted[requests[row.case_id]["organization"]]}
            for row in dataset.holdout
        ]}
    else:
        report = run(measured=args.measure)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
