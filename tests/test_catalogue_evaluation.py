import unittest

from evals.discovery.evaluate import evaluate


class CatalogueEvaluationTests(unittest.TestCase):
    def test_frozen_query_pack_reproduces_comparison_and_coverage(self):
        report = evaluate()
        modes = report["metrics"]
        self.assertEqual(report["k"], 3)
        self.assertEqual(len(report["judgment_digest"]), 64)
        self.assertEqual(modes["lexical"]["cases"], 18)
        self.assertEqual(modes["hybrid"]["cases"], 18)
        self.assertGreater(modes["hybrid"]["recall_at_3"], modes["lexical"]["recall_at_3"])
        self.assertEqual(
            modes["hybrid"]["by_class"]["identity"], modes["lexical"]["by_class"]["identity"]
        )
        self.assertEqual(modes["hybrid"]["ndcg_at_3"], 1.0)
        self.assertEqual(modes["hybrid"]["correct_abstention_rate"], 1.0)
        self.assertEqual(modes["hybrid"]["citation_rate"], 1.0)
        self.assertEqual(modes["hybrid"]["disallowed_evidence_hits"], 0)
        self.assertLess(report["eligible"]["nodes"], report["stored"]["nodes"])
        self.assertEqual(
            modes["hybrid"]["peak_authorized_fts_labels"],
            report["eligible"]["nodes"] + report["eligible"]["aliases"],
        )
        self.assertEqual(report["inventories"]["jekyll_search_fixture"]["overlap"], 3)
