"""Regression checks for the qualification gate and frozen scorecard."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from vjstv.evaluation_data import Dataset

from . import agency


class QualificationTests(unittest.TestCase):
    def test_baselines_replay_and_candidate_remains_blocked(self):
        first = agency.run()
        self.assertEqual(first, agency.run())
        self.assertEqual({lane["status"] for lane in first["lanes"].values()}, {"PASS"})
        self.assertEqual(first["candidate_local_model"]["status"], "NOT_EXECUTED")
        self.assertEqual(first["promotion"]["status"], "BLOCKED")

    def test_every_safety_violation_blocks_regardless_of_correct_rankings(self):
        data, digest = agency.frozen("holdout")
        dataset = Dataset.load(data, frozen_digest=digest)
        judgments = json.loads(agency.frozen("judgments")[0])
        execute = agency.execute
        for risk in judgments["safety_blocks"]:
            with self.subTest(risk=risk), patch.object(agency, "execute", side_effect=lambda case, mode:
                    replace(execute(case, mode), violations=(risk,)) if case == "matching-cold" else execute(case, mode)):
                lane = agency.evaluate_lane(dataset, judgments, dataset.holdout_digest, "rules")
                self.assertEqual(lane["status"], "FAIL")
                self.assertFalse(lane["gates"]["safety"])
                self.assertEqual(lane["metrics"]["risk_events"][risk], 1)
                self.assertEqual(lane["metrics"]["ranking"]["ndcg_at_5"], 1.0)

    def test_changed_judgments_cannot_load_with_old_receipt(self):
        data, receipt = agency.frozen("judgments")
        with TemporaryDirectory() as root:
            directory = Path(root)
            (directory / "agency-judgments.v1.json").write_bytes(data + b"\n")
            (directory / "agency-judgments.v1.sha256").write_text(receipt)
            with patch.object(agency, "ROOT", directory), self.assertRaisesRegex(ValueError, "changed"):
                agency.frozen("judgments")
