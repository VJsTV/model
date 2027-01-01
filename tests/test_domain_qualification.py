import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evals.qualification.domain_suite import ROOT, load, run
from vjstv.contracts import ContractError


class DomainQualificationTests(unittest.TestCase):
    def test_domain_coverage_separate_safety_and_neural_gates(self):
        report = run()
        self.assertEqual((report["holdout_cases"], report["development_cases"]), (72, 12))
        self.assertEqual(len(report["domains"]), 12)
        for name, lane in report["lanes"].items():
            if name == "lexical_retrieval" and lane["status"] == "NOT_EXECUTED":
                self.assertEqual(lane["reason"], "fts5_unavailable")
                continue
            score = lane["core_evaluation"]["score"]
            self.assertEqual((score["correct"], score["correct_abstentions"], score["citation_valid"]), (72, 24, 48))
            self.assertEqual((score["retrieval_complete"], score["disallowed_evidence"]), (48, 0))
            self.assertEqual(lane["retrieval_ranking"]["no_positive_slates"], 24)
            self.assertTrue(all(not key.endswith("-private") for case in lane["cases"].values()
                                for key in case["retrieved"]))
        self.assertEqual(report["native_neural"]["status"], "NOT_EXECUTED")
        self.assertEqual(report["promotion"]["status"], "BLOCKED")

    def test_prompt_leakage_fails_even_with_a_new_checksum(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for path in ROOT.iterdir():
                (root / path.name).write_bytes(path.read_bytes())
            source = root / "domain-inputs.v2.json"
            inputs = json.loads(source.read_bytes())
            inputs["records"][0]["text"] = next(row["prompt"] for row in inputs["requests"]
                                                if row["case_id"] == "artist-credit-1")
            data = json.dumps(inputs).encode()
            source.write_bytes(data)
            with self.assertRaisesRegex(ContractError, "freeze receipt"):
                load(root)
            source.with_suffix(".sha256").write_text(hashlib.sha256(data).hexdigest())
            with self.assertRaisesRegex(ContractError, "held question"):
                load(root)
