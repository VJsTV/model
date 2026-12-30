import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/engineering/status_demo.py"


class EngineeringStatusDemoTests(unittest.TestCase):
    def run_demo(self, *args):
        if shutil.which("git") is None:
            self.skipTest("synthetic checkout requires Git")
        process = subprocess.run([sys.executable, str(DEMO), *args], cwd=ROOT, stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, timeout=15)
        self.assertTrue(process.stdout, process.stderr)
        result = json.loads(process.stdout)
        before = result["replay"]["before"]
        if before and before["status"] == "isolation_unavailable":
            self.skipTest("isolated fixture runner unavailable")
        self.assertEqual(process.returncode, 0, process.stderr)
        return result

    def test_find_cause_rehearse_and_review_the_patch(self):
        result = self.run_demo()
        self.assertEqual(result["schema_version"], "1")
        source = result["source"]["revision"]
        self.assertEqual(result["ci_diagnostic"]["run"]["revision"], source)
        self.assertEqual(result["ci_diagnostic"]["artifact_state"], "verified_digest")
        self.assertEqual({cite["path"] for group in result["failure_source_links"] for cite in group},
                         {"api/broadcast_status.py", "tests/test_status.py"})
        self.assertEqual(result["route_evidence"][0]["path"], "worker/index.js")
        status, dates, playback, missing = result["answers"]
        self.assertEqual(status["answer"], "return heartbeat_fresh")
        self.assertEqual((status["citations"][0]["first_line"], status["citations"][0]["last_line"]), (2, 3))
        self.assertEqual(dates["citations"][0]["symbol"], "test_event_dates_are_inclusive")
        self.assertIn("README.md", {candidate["path"] for candidate in result["lexical_candidates"]})
        self.assertTrue(playback["abstained"] and missing["abstained"])
        self.assertEqual(result["denied_drive"], {"trace_id": "demo:denied-drive", "abstained": True,
                         "reason": "evidence_denied", "retrieval_allowed": False, "model_requests": 0})
        self.assertEqual(result["diagnosis"]["confidence"], "reproduced")
        self.assertEqual(result["diagnosis"]["citation"]["revision"], source)
        replay = result["replay"]
        self.assertEqual(replay["comparison"], {"state": "fixture_fixed", "expected_cases": 4,
                                              "before_matched": 3, "after_matched": 4})
        self.assertIn("+    return heartbeat_fresh and frames_advanced", replay["proposal"]["diff"])
        self.assertEqual(replay["before"]["fixture_plan_sha256"], replay["after"]["fixture_plan_sha256"])
        self.assertEqual(result["impact"]["affected_tests"], ["tests/test_status.py"])
        self.assertTrue(all(check["state"] == "not_run" for check in result["impact"]["checks"]))
        [archive] = result["review"]["archived_claims"]
        self.assertEqual(archive["status"], "historical")
        self.assertEqual(archive["record"]["statement"], "Heartbeat alone proves playback.")
        self.assertIn("README.md", archive["record"]["pins"][0]["locator"])
        self.assertRegex(status["model_digest"], r"^sha256:[a-f0-9]{64}$")
        self.assertFalse(result["review"]["archive_recalled"])
        self.assertTrue(result["review"]["repair_recalled"])
        [entry] = result["review"]["repair_history"]
        self.assertEqual(entry["record"]["patch_digest"], replay["proposal"]["patch_sha256"])
        self.assertEqual(entry["record"]["repair"]["after"]["outcome"], "passed")
        self.assertNotEqual(source, result["authority_revision_after"])
        self.assertTrue(result["after_source_change"]["abstained"])
        self.assertFalse(result["repair_recalled_after_source_change"])
        self.assertTrue(result["checkout_clean"])
        self.assertEqual((result["deployment"], result["playback"]), ("unobserved", "unobserved"))

    def test_partial_fix_and_absent_review_remain_out_of_recall(self):
        failing = self.run_demo("--failing-patch")
        self.assertEqual(failing["replay"]["comparison"]["state"], "still_failing")
        self.assertFalse(failing["review"]["repair_recalled"])
        self.assertEqual(failing["review"]["repair_history"], [])
        unreviewed = self.run_demo("--without-review")
        self.assertEqual(unreviewed["replay"]["comparison"]["state"], "fixture_fixed")
        self.assertEqual(unreviewed["review"]["repair"]["state"], "review_pending")
        self.assertFalse(unreviewed["review"]["repair_recalled"])
