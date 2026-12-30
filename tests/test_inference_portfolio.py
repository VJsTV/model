import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PortfolioTests(unittest.TestCase):
    def test_synthetic_portfolio_replays_all_roles_and_distinguishes_baselines(self):
        result = subprocess.run([sys.executable, str(ROOT / "evals/portfolio/benchmark.py"),
                                 "--samples", "1", "fixture"], check=True, capture_output=True,
                                text=True, timeout=45)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], "1")
        self.assertTrue(all(item["state"] == "unqualified" for item in report["candidate_inventory"]))
        runs = {(run["model_id"], run["context_limit"]):run for run in report["runs"]}
        self.assertEqual(set(runs), {(name, limit) for name in ("fixture-exact", "fixture-weak")
                                     for limit in (4096, 16384)})
        for (name, limit), run in runs.items():
            exact = name == "fixture-exact"
            self.assertEqual(run["state"], "synthetic_measured")
            self.assertEqual(run["attempts"], 12)
            self.assertEqual(run["expected_outcomes"], 12 if exact else 10)
            self.assertEqual(run["ranking"], {"attempts":1,"correct":int(exact)})
            results = {case["id"]:case for case in run["cases"]}
            self.assertEqual(results["memory-refusal"]["statuses"], {"out_of_memory":1})
            self.assertEqual(results["schema-malformed"]["statuses"], {"invalid_output":1})
            self.assertGreater(run["metrics"]["input_tokens"]["p50"], limit - 800)
            self.assertIsNone(run["metrics"]["peak_device_bytes"])
        for private_field in ('"prompt"','"media"','"output"','"embedding_vector"'):
            self.assertNotIn(private_field, result.stdout)
