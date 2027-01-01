"""Tests for held-out repair receipts and the reproducible engineering example."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from vjstv.ci.qualification import qualify
from vjstv.ci.replay import Comparison, Replay
from vjstv.sandbox.runner import FixtureCase, FixturePlan
from vjstv.sandbox.snapshot import SourceFile, SourceSnapshot

ROOT = Path(__file__).resolve().parents[1]


class EngineeringQualificationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = SourceSnapshot("a" * 40, (SourceFile("api.py", b"def target(value):\n    return value\n"),))
        self.base = FixturePlan("base", "api.py", "target", (FixtureCase((0,), 0),))
        self.independent = FixturePlan("holdout", "api.py", "target", (FixtureCase((1,), 1),))
        self.broker = Mock()

    def test_holdout_must_be_disjoint_and_target_the_same_symbol(self):
        for plan in (replace(self.independent, cases=self.base.cases), replace(self.independent, function="unrelated"),
                     replace(self.independent, fixture_id=self.base.fixture_id)):
            with self.subTest(plan=plan), self.assertRaisesRegex(ValueError, "separate inputs"):
                qualify(self.broker, self.snapshot, self.base, plan, propose=Mock(), current=lambda: True)
        self.broker.dispatch.assert_not_called()

    def test_receipt_must_bind_the_same_tested_patch_and_authority(self):
        after = {"changed_paths": ["api.py"], "limits": {}, "patch_sha256": "b" * 64,
                 "proposal_id": "c" * 64, "tested_sha256": "d" * 64}
        result = Replay(Comparison("fixture_fixed", 1, 0, 1), proposal={"proposal_id": after["proposal_id"]}, after=after)
        self.broker.dispatch.return_value = after | {"proposal_id": "another"}
        with patch("vjstv.ci.qualification.rehearse", return_value=result), patch(
                "vjstv.ci.qualification._receipt", return_value=True):
            rejected = qualify(self.broker, self.snapshot, self.base, self.independent, propose=Mock(), current=lambda: True)
            self.assertEqual(rejected.state, "holdout_invalid")
            current = Mock(side_effect=(True, False))
            withdrawn = qualify(self.broker, self.snapshot, self.base, self.independent, propose=Mock(), current=current)
            self.assertEqual(withdrawn.to_wire(), {"schema_version": "1", "state": "unavailable",
                                                  "replay": None, "holdout": None})

    def test_independent_runner_rejects_a_regression_passing_shortcut(self):
        script = ROOT / "examples/engineering/repair_qualification.py"
        run = subprocess.run([sys.executable, str(script), "--require-complete"], cwd=ROOT, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=15)
        self.assertTrue(run.stdout, run.stderr)
        result = json.loads(run.stdout)
        if result["metrics"]["not_executed"]:
            self.skipTest("local fixture sandbox unavailable")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(result["metrics"], {"cases": 6, "diagnosis_decisions_correct": 6, "patches_proposed": 3,
                                           "independently_qualified": 2, "narrow_patches_rejected": 1,
                                           "required_abstentions": 3, "not_executed": 0, "human_acceptance": "NOT_EXECUTED"})
        failed = next(row for row in result["cases"] if row["state"] == "holdout_regression")
        self.assertEqual(failed["qualification"]["replay"]["comparison"]["state"], "fixture_fixed")
        self.assertTrue(all(check["state"] == "not_run" for check in failed["impact"]["checks"]))
        self.assertEqual((result["deployment"], result["playback"]), ("unobserved", "unobserved"))
