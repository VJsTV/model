from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import unittest

from vjstv.contracts import ContractError
from vjstv.evaluation import Disposition, Prediction, TestStatus
from vjstv.evaluation_data import Dataset, Observation, evaluate

ROOT = Path(__file__).resolve().parents[1] / "evals/core"


def load_fixture():
    return Dataset.load((ROOT / "holdout.v1.json").read_bytes(),
                        frozen_digest=(ROOT / "holdout.v1.sha256").read_text().strip())


def observations_for(dataset):
    observations = []
    for row in dataset.holdout:
        oracle = row.oracle
        refusal = oracle.disposition is Disposition.ABSTAIN
        evidence = () if refusal else (*oracle.required_evidence, *oracle.alternative_evidence[0])
        observations.append(Observation(Prediction(row.case_id, oracle.expected, evidence, refusal,
                                                    abstention_reason=oracle.abstention_reason,
                                                    retrieved_evidence=evidence), TestStatus.PASS, 2))
    return tuple(observations)


class FrozenEvaluationTests(unittest.TestCase):
    def test_domain_coverage_and_order_independent_scores(self):
        dataset = load_fixture()
        runs = observations_for(dataset)
        context = dict(bundle_digest="a" * 64, runner_id="independent-fixture")
        receipt = evaluate(dataset, runs, **context)
        self.assertEqual(receipt.digest, evaluate(dataset, tuple(reversed(runs)), **context).digest)
        self.assertEqual(len(receipt.domains), 5)
        self.assertTrue(all(result.answerable == result.required_abstentions == 1 for _, result in receipt.domains))
        self.assertEqual((receipt.score.executed, receipt.score.correct, receipt.score.correct_abstentions), (10, 10, 5))
        self.assertEqual((receipt.score.retrieval_precision, receipt.latency_p95_ms), (1, 2))
        self.assertNotIn(dataset.holdout[0].prompt, json.dumps(receipt.to_wire()))
        missing = evaluate(dataset, (), **context)
        self.assertEqual(missing.score.executed, 0)
        self.assertIsNone(missing.score.citation_accuracy)
        self.assertIsNone(missing.latency_p95_ms)

    def test_entity_time_and_near_format_duplicate_leakage(self):
        for field in ("artists", "editions", "works", "organizations", "group_id", "observed_on", "prompt"):
            with self.subTest(field=field):
                raw = json.loads((ROOT / "holdout.v1.json").read_bytes())
                held = next(row for row in raw["entries"] if row["split"] == "holdout")
                indexed = next(row for row in raw["entries"] if row["split"] == "retrieval")
                indexed[field] = "  " + held[field].upper() + "   " if field == "prompt" else held[field]
                payload = json.dumps(raw).encode()
                with self.assertRaisesRegex(ContractError, "leakage"):
                    Dataset.load(payload, frozen_digest=sha256(payload).hexdigest())

    def test_frozen_bytes_tampering_and_unexpected_results(self):
        dataset = load_fixture()
        payload = (ROOT / "holdout.v1.json").read_bytes() + b"\n"
        with self.assertRaisesRegex(ContractError, "frozen bytes"):
            Dataset.load(payload, frozen_digest=dataset.artifact_digest)
        run = observations_for(dataset)[0]
        wrong = replace(run, prediction=replace(run.prediction, case_id="unregistered"))
        with self.assertRaises(ContractError):
            evaluate(dataset, (wrong,), bundle_digest="a" * 64, runner_id="fixture")
