import json
import unittest

from evals.agency.matching_replay import FIXTURE, replay


class MatchingReplayTests(unittest.TestCase):
    def test_frozen_quality_replay_measures_all_intents_and_paid_spend_invariance(self):
        report = replay(json.loads(FIXTURE.read_bytes()))
        self.assertEqual(report["learned_reranking"]["status"], "NOT_EXECUTED")
        for mode, result in report["results"].items():
            with self.subTest(mode=mode):
                summary = result["summary"]
                self.assertEqual(summary["ranking_cases"], 8)
                self.assertEqual(summary["positive_cases"], 6)
                self.assertEqual(summary["cold_start_cases"], 2)
                self.assertEqual(summary["unsupported_recommendations"], 0)
                self.assertEqual(summary["feasible_team_rate"], 1)
                self.assertEqual(summary["greedy_feasible_team_rate"], 0)
                self.assertTrue(summary["spend_invariant"])
                positive, negative = result["teams"]
                self.assertTrue(positive["matches_expected_team"])
                self.assertFalse(negative["found_complete_team"])
                self.assertEqual(negative["unfilled_roles"], ["projection"])
        semantic = report["results"]["local_embedding"]["summary"]
        self.assertGreater(semantic["embedding_recommendations"], 0)
        self.assertEqual(semantic["cold_start_recall_at_5"], 1)
