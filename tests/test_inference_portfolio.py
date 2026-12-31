import json
from pathlib import Path
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from evals.portfolio.benchmark import evaluate, parse_cases, socket_client
from evals.portfolio.compare import compare

ROOT = Path(__file__).resolve().parents[1]


class PortfolioTests(unittest.TestCase):
    def test_synthetic_portfolio_replays_all_roles_and_distinguishes_baselines(self):
        result = subprocess.run([sys.executable, str(ROOT / "evals/portfolio/benchmark.py"),
                                 "--samples", "1", "fixture"], check=True, capture_output=True,
                                text=True, timeout=45)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], "2")
        self.assertTrue(all(item["state"] == "unqualified" for item in report["candidate_inventory"]))
        runs = {(run["model_id"], run["context_limit"]):run for run in report["runs"]}
        self.assertEqual(set(runs), {(name, limit) for name in ("fixture-exact", "fixture-weak")
                                     for limit in (4096, 16384)})
        for (name, limit), run in runs.items():
            exact = name == "fixture-exact"
            self.assertEqual(run["state"], "synthetic_measured")
            self.assertEqual(run["attempts"], 17)
            self.assertEqual(run["expected_outcomes"], 17 if exact else 15)
            ranks = {rank["id"]: (rank["attempts"], rank["correct"]) for rank in run["ranking"]}
            self.assertEqual(ranks, {"text-identity": (1, int(exact)), "audio-pattern": (1, 1),
                                     "rerank-technique": (1, 1)})
            self.assertEqual(report["suite"], "smoke")
            self.assertEqual(report["energy"], {"state": "not_measured"})
            self.assertIsNone(run["metrics"]["decode_tokens_per_second"])
            results = {case["id"]:case for case in run["cases"]}
            self.assertEqual(results["memory-refusal"]["statuses"], {"out_of_memory":1})
            self.assertEqual(results["schema-malformed"]["statuses"], {"invalid_output":1})
            self.assertGreater(run["metrics"]["input_tokens"]["p50"], limit - 800)
            self.assertIsNone(run["metrics"]["peak_device_bytes"])
        for private_field in ('"prompt"','"media"','"output"','"embedding_vector"'):
            self.assertNotIn(private_field, result.stdout)

    def test_paired_rerank_cannot_vary_the_query_between_document_scores(self):
        suite_file = ROOT / "evals/portfolio/cases.v2.json"
        raw = json.loads(suite_file.read_bytes())
        case = next(case for case in raw["cases"] if case["id"] == "rerank-decoy")
        case["prompt"] = '{"query":"different query","document":"same unrelated text"}'
        with self.assertRaisesRegex(ValueError, "must use the same query"):
            parse_cases(raw)

    def test_comparison_rejects_smoke_and_filters_incomplete_failing_and_oversized_models(self):
        def measured_case(passed, peak):
            return {"capability": "coding", "state": "measured", "attempts": 2, "expected_outcomes": passed,
                    "statuses": {"completed": 2},
                    "metrics": {"p95_wall_ms": 10, "peak_process_tree_rss_bytes": None,
                                "peak_worker_rss_bytes": {"max": peak}}}

        def run(letter, weight, *, passed=2, peak=100, count=2, engine="llama.cpp"):
            return {"target": "cpu", "engine": engine, "model_digest": "sha256:" + letter * 64,
                    "fixture_padding": engine == "fixture", "state": "unqualified_measurement",
                    "context_limit": 4096, "weight_bytes": weight, "timeout_ms": 5000,
                    "cases": [measured_case(passed, peak) for _ in range(count)], "ranking": []}

        runs = [run("a", 900), run("b", 500), run("c", 30, passed=1), run("d", 20, count=1),
                run("e", 10, peak=1000), run("f", 0, engine="fixture")]
        report = {"schema_version": "2", "case_digest": "sha256:" + "a" * 64,
                  "readiness": "preflight_passed", "suite": "smoke", "runs": runs}
        criteria = {"minimum_cases": 2, "pass_percent": 100, "max_wall_ms": 100, "max_ram_bytes": 100}
        with self.assertRaisesRegex(ValueError, "independently pinned"):
            compare([report], **criteria)
        report["suite"] = "pinned_holdout"
        shortlist = compare([report], **criteria)
        chosen = next(candidate for candidate in shortlist["candidates"] if candidate["role"] == "coding")
        self.assertEqual(chosen["model_digest"], "sha256:" + "b" * 64)
        self.assertEqual(chosen["state"], "candidate_for_independent_review")
        self.assertEqual(sum(row["state"] == "unqualified" for row in shortlist["candidates"]), 7)


    def test_unavailable_or_mismatched_broker_yields_no_native_measurements(self):
        manifest = SimpleNamespace(digest="sha256:" + "a" * 64, capabilities=("text",),
                                   limits=SimpleNamespace(context_tokens=4096, output_tokens=128,
                                                          timeout_ms=1000, prefill_tokens=None, kv_cache_bits=None),
                                   engine="llama.cpp", target="cpu", files=(), quantization="gguf", model_id="test")
        socket = Path("/private/nonexistent.sock")
        with patch("evals.portfolio.benchmark.health", side_effect=FileNotFoundError):
            self.assertEqual(socket_client(manifest, socket), ("broker_unavailable", None))
        with patch("evals.portfolio.benchmark.health", return_value={"status": "preflight_passed",
                                                                   "model_digest": "sha256:" + "b" * 64}):
            readiness, client = socket_client(manifest, socket)
        self.assertEqual(readiness, "broker_digest_mismatch")
        measurements = evaluate([{"id": "test", "capability": "text", "output_tokens": 40}], [],
                                manifest, client, 2, 4096)
        self.assertEqual(measurements["state"], "not_executed")
        self.assertEqual(measurements["attempts"], 0)
        self.assertEqual(measurements["cases"][0]["reason"], "broker_preflight_failed")
