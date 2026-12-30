"""Compare independently frozen synthetic inputs against offline baselines."""
from __future__ import annotations

from argparse import ArgumentParser
import json
from pathlib import Path
import platform
import re
from time import perf_counter

from vjstv.evaluation import Prediction, TestStatus
from vjstv.evaluation_data import Dataset, Observation, digest_object, evaluate

ROOT = Path(__file__).resolve().parent


def _words(text):
    return set(re.findall(r"[a-z]+", text.casefold()))


def _predict(mode, row, records):
    # Route metadata and source records are separate from the held-out scoring oracle.
    route = records["routes"][row.case_id]
    if mode == "grounded" and route.get("stop"):
        return Prediction(row.case_id, "", (), True, abstention_reason=route["stop"], retrieved_evidence=())
    candidates = records["evidence"][row.domain]
    if mode == "lexical":
        query = _words(row.prompt)
        candidates = sorted(candidates, key=lambda source: -len(query & _words(source["index_text"])))[:1]
    elif mode == "lookup" and route.get("stop"):
        # A simple lookup has no classifier or policy reason adapter.
        return Prediction(row.case_id, "", (), True, retrieved_evidence=())
    evidence = tuple(source["id"] for source in candidates)
    return Prediction(row.case_id, candidates[0]["fact"], evidence, False, retrieved_evidence=evidence)


def run():
    frozen_digest = (ROOT / "holdout.v1.sha256").read_text().strip()
    dataset = Dataset.load((ROOT / "holdout.v1.json").read_bytes(), frozen_digest=frozen_digest)
    records = json.loads((ROOT / "sources.v1.json").read_bytes())
    results = {}
    for mode in ("lookup", "lexical", "model_alone", "grounded"):
        observations = []
        if mode != "model_alone":
            for row in dataset.holdout:
                start = perf_counter()
                prediction = _predict(mode, row, records)
                observations.append(Observation(prediction, TestStatus.PASS, (perf_counter() - start) * 1000))
        report = evaluate(dataset, tuple(observations), bundle_digest=digest_object([mode, records]),
                          runner_id="offline-fixture-v1")
        results[mode] = {"status": "MEASURED" if observations else "NOT_EXECUTED", "report": report.to_wire()}
    return {"schema_version":"1", "python":platform.python_version(), "platform":platform.system(), "results":results}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = json.dumps(run(), indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(data, encoding="utf-8")
    else:
        print(data, end="")


if __name__ == "__main__":
    main()
