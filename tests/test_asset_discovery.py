from dataclasses import replace
from datetime import timedelta
import json
import unittest

from evals.discovery.benchmark import FIXTURE, load, run
from vjstv.discovery.search import Discovery, Promotion, Query, Relation, SemanticMatch


def ids(report, lane="organic"):
    return [hit["asset"]["asset_id"] for hit in report[lane]]


class AssetDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_bytes())
        self.local, self.search = load(self.fixture)

    def test_frozen_queries_measure_relevance_cold_start_and_no_result_rate(self):
        comparison = run(self.fixture)["comparison"]
        self.assertAlmostEqual(comparison["lexical"]["summary"]["recall_at_10"], .625)
        self.assertEqual(comparison["hybrid"]["summary"]["recall_at_10"], 1)
        self.assertGreater(comparison["hybrid"]["summary"]["ndcg_at_10"],
                           comparison["lexical"]["summary"]["ndcg_at_10"])
        cases = {item["case"]: item for item in comparison["hybrid"]["cases"]}
        self.assertEqual(cases["exact-id"]["ranked_ids"], ["grid-repeat"])
        self.assertEqual(cases["duplicate-and-diversity"]["unique_creators"], 2)
        self.assertNotIn("grid-repeat", cases["duplicate-and-diversity"]["ranked_ids"])
        for name in ("expired", "unavailable", "unknown-artist-or-festival"):
            self.assertTrue(cases[name]["no_result"])

    def test_facets_preserve_known_alpha_and_compatibility(self):
        self.assertEqual(ids(self.search.search(Query("FI", alpha=True))), ["dome-texture"])
        self.assertEqual(ids(self.search.search(Query("FI", alpha=False))), [])
        compatible = self.search.search(Query("FI", application=("touchdesigner", (2, 0, 0))))
        self.assertEqual(set(ids(compatible)), {"mapped-facade", "shader-code"})
        self.assertEqual(ids(self.search.search(Query("GB", phrase="geometric"))), [])

    def test_rights_scope_is_projected_before_rank_and_rechecked_after(self):
        """A removal during semantic retrieval reruns over the new allowed set."""
        candidates = []

        def semantic(query, assets):
            candidates.append({asset.asset_id for asset in assets})
            for asset in assets:
                if asset.asset_id == "grid-new":
                    self.local.hidden.add(asset.evidence.evidence_id)
                    yield SemanticMatch(asset.asset_id, asset.revision, 3, (asset.evidence,))

        finder = Discovery(self.local.catalogue, clock=lambda: self.local.now, semantic=semantic)
        result = finder.search(Query("FI", phrase="geometry"))
        self.assertIn("grid-new", candidates[0])
        self.assertNotIn("grid-new", candidates[-1])
        self.assertNotIn("expired-loop", candidates[0])
        self.assertNotIn("offline-loop", candidates[0])
        self.assertNotIn("grid-new", ids(result))

    def test_related_and_multimodal_matches_only_use_admitted_pinned_evidence(self):
        evidence = self.local.evidence("project-ref")
        graph = lambda assets: (
            Relation(asset.asset_id, asset.revision, "project", "performance-project",
                     "Immersive motion", (evidence,))
            for asset in assets if asset.asset_id in {"grid-new", "mapped-facade"}
        )
        clip = self.local.evidence("clip-ref")
        finder = Discovery(
            self.local.catalogue, clock=lambda: self.local.now, graph=graph,
            semantic=lambda query, assets: (
                SemanticMatch("shader-code", "asset-r1", .8, (clip,), "clip-1", (200, 400)),
                SemanticMatch("expired-loop", "asset-r1", .9, (clip,)),
                SemanticMatch("mapped-facade", "old-revision", .9, (clip,)),
            ) if query.phrase == "unmatched" else (),
        )
        related = finder.search(Query("FI", related_to="grid-new", phrase="facade"))
        self.assertEqual(ids(related), ["mapped-facade"])
        self.assertEqual(related["organic"][0]["related"][0]["target_id"], "performance-project")
        report = finder.search(Query("FI", phrase="unmatched"))
        self.assertEqual(ids(report), ["shader-code"])
        self.assertEqual(report["organic"][0]["reasons"][0]["timed_ms"], [200, 400])
        self.local.hidden.add("clip-ref")
        self.assertEqual(ids(finder.search(Query("FI", phrase="unmatched"))), [])
        self.local.hidden.remove("clip-ref")
        self.local.hidden.add("project-ref")
        self.assertEqual(ids(finder.search(Query("FI", related_to="offline-loop"))), [])

    def test_promoted_lane_is_disclosed_and_does_not_change_organic_order(self):
        item = Promotion("grid-new", "asset-r1", self.local.now - timedelta(seconds=1),
                         self.local.now + timedelta(seconds=1), self.local.evidence("promotion"))
        finder = Discovery(self.local.catalogue, clock=lambda: self.local.now, promotions=lambda: (item,))
        query = Query("FI", phrase="geometric", limit=1, hybrid=False)
        baseline = self.search.search(query)["organic"]
        result = finder.search(query)
        self.assertEqual(result["organic"], baseline)
        self.assertEqual(ids(result, "promoted"), ["grid-new"])
        self.assertEqual(result["promoted"][0]["disclosure"], "Promoted")
        self.assertEqual(finder.search(replace(query, limit=2))["promoted"], [])
        self.local.now = item.expires_at
        self.assertEqual(finder.search(query)["promoted"], [])
