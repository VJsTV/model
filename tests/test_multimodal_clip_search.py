from dataclasses import replace
from datetime import date
from importlib.util import find_spec
import json
import unittest
from unittest.mock import patch

from evals.av_retrieval.replay import FIXTURE, _query, corpus, replay
from vjstv.contracts import Decision
from vjstv.embeddings.index import Dependency
from vjstv.media import PlaybackReference
from vjstv.retrieval import Mode, Query, Seek, search, similar_to
from vjstv.retrieval.bridges import ProductionBinding, catalogue_claims
from vjstv.rights import RightsAction
from vjstv.rights_policy import RightsDecision, RightsReason


class SearchFixture(unittest.TestCase):
    def setUp(self):
        pack = json.loads(FIXTURE.read_bytes())
        ctx = corpus(pack, distractors=0)
        self.index, self.clips, self.authority, self.graph, _ = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.queries = {item["id"]: item for item in pack["queries"]}

    def run_query(self, name, mode="hybrid"):
        return search(
            self.index,
            self.clips,
            _query(self.queries[name], mode, 3),
            self.authority,
            catalogue_claims=self.graph,
        )


class TimedSearchTests(SearchFixture):
    def test_hybrid_fuses_channels_and_returns_exact_recording_clocks(self):
        [first, *_] = self.run_query("facade").hits
        self.assertEqual(
            (first.clip_id, first.segment.start_ms, first.segment.end_ms), ("facade", 8000, 13000)
        )
        self.assertTrue(
            {"text", "video", "catalogue"} <= {reason.channel for reason in first.reasons}
        )
        self.assertTrue(all(reason.evidence for reason in first.reasons))
        self.assertIsNone(first.seek)
        self.assertNotIn("values", json.dumps(self.run_query("facade").to_wire()))
        self.assertEqual(
            self.run_query("exact").hits[0].reasons[0].span.recording_id, "creative-coding"
        )

    def test_caption_missing_visual_modality_and_private_clip(self):
        with patch.object(
            self.index, "eligible", side_effect=AssertionError("lexical baseline read vectors")
        ):
            hit = self.run_query("caption", "lexical").hits[0]
        self.assertEqual((hit.clip_id, hit.segment.start_ms), ("caption", 7600))
        self.assertTrue(any(reason.channel == "lexical" for reason in hit.reasons))
        self.assertFalse(self.run_query("withheld").hits)
        self.assertEqual(self.run_query("audio-example").hits[0].clip_id, "tone")

    def test_seek_requires_allowed_rendition_clock_and_view_grant(self):
        original = next(row for row in self.clips if row.id == "facade")
        source = original.source
        view = replace(source.rights, scope=replace(source.rights.scope, action=RightsAction.VIEW))
        playback = PlaybackReference(
            "fixture-route",
            view.scope.edition_id,
            "fixture-provider",
            "fixture-asset",
            source.extraction,
        )
        clip = replace(original, seek=Seek(playback, view, 5000, 13000, 0))
        query = Query.parse(Query("facade").to_wire())
        authority = replace(self.authority, seek_allowed=lambda *_: True)
        self.assertIsNone(search(self.index, (clip,), query, authority).hits[0].seek)
        decide = authority.media.rights.decide

        def permits(use, now):
            return (
                RightsDecision(Decision.ALLOW, RightsReason.ALLOWED)
                if use == view
                else decide(use, now)
            )

        with patch.object(authority.media.rights, "decide", side_effect=permits):
            hit = search(self.index, (clip,), query, authority).hits[0]
        self.assertEqual((hit.seek.reference_id, hit.seek.at_ms), ("fixture-route", 3000))

    def test_revocation_removes_lexical_and_vector_matches(self):
        facade = next(clip for clip in self.clips if clip.id == "facade")
        self.index.revocations.add(Dependency.ASSET, facade.source.asset_sha256)
        for mode in ("lexical", "exact_cosine", "hybrid"):
            self.assertNotIn("facade", {hit.clip_id for hit in self.run_query("facade", mode).hits})
        self.assertTrue(self.run_query("facade", "exact_cosine").hits)

    def test_source_revision_change_requires_new_matching_embeddings(self):
        original = next(row for row in self.clips if row.id == "facade")
        revised = replace(
            original.source,
            asset_sha256="9" * 64,
            extraction=replace(original.source.extraction, source_revision="v2"),
        )
        clip = replace(original, source=revised, binding_sha256="8" * 64)
        access = self.authority.media
        authority = replace(
            self.authority,
            media=replace(
                access,
                binding_allowed=lambda source, digest: (
                    (source, digest) == (revised, clip.binding_sha256)
                    or access.binding_allowed(source, digest)
                ),
            ),
        )
        self.assertFalse(
            search(
                self.index, (clip,), _query(self.queries["facade"], "exact_cosine", 3), authority
            ).hits
        )
        result = search(self.index, (clip,), Query("masonry", mode=Mode.LEXICAL), authority)
        self.assertEqual(result.hits[0].clip_id, "facade")

    def test_overlap_similarity_and_facets(self):
        results = self.run_query("abstract").hits
        self.assertEqual(sum(hit.segment.recording_id == "geometric" for hit in results), 1)
        related = similar_to(self.index, self.clips, "facade", self.authority, limit=3)
        self.assertEqual(related.hits[0].clip_id, "masonry")
        self.assertNotIn("facade", {hit.clip_id for hit in related.hits})
        facet = Query(facets=("technique/mapping",))
        result = search(self.index, self.clips, facet, self.authority, catalogue_claims=self.graph)
        self.assertEqual([hit.clip_id for hit in result.hits], ["facade"])
        hidden = replace(
            self.authority, claim_allowed=lambda _, row: row.facet != "technique/mapping"
        )
        result = search(self.index, self.clips, facet, hidden, catalogue_claims=self.graph)
        self.assertFalse(result.hits)

    def test_fixture_metrics_measure_quality_and_cost(self):
        result = replay(distractors=0, rounds=1)
        self.assertGreater(
            result["runs"]["hybrid"]["ndcg_at_k"], result["runs"]["lexical"]["ndcg_at_k"]
        )
        self.assertEqual(result["runs"]["hybrid"]["negative_cases_passed"], 1)
        self.assertGreater(result["runs"]["exact_cosine"]["peak_traced_python_bytes"], 0)
        self.assertGreater(
            result["storage"]["vector_database_bytes"], result["storage"]["logical_vector_bytes"]
        )


_CATALOGUE = find_spec("vjstv.catalog")


@unittest.skipUnless(
    _CATALOGUE is not None and _CATALOGUE.origin is not None, "requires the separate catalogue PR"
)
class CatalogueBridgeTests(SearchFixture):
    def test_catalogue_proof_chain_uses_current_sqlite_review(self):
        from vjstv.catalog import Access, Catalog
        from vjstv.catalog.contracts import Edge, Key, Kind, Node, Relation, Snapshot
        from vjstv.identity.contracts import ClaimState, Proof

        clip = next(clip for clip in self.clips if clip.id == "facade")
        clip = replace(clip, production_kind="performance", production_id="facade")
        left, right, unused = (
            Key(Kind.PERFORMANCE, "facade"),
            Key(Kind.TECHNIQUE, "mapping"),
            Key(Kind.SYSTEM, "system"),
        )
        ref = clip.source.extraction
        known = tuple(
            Node(key, text, ref.classification, Proof(claim, ref, ClaimState.VERIFIED))
            for key, text, claim in (
                (left, "Performance", "source"),
                (right, "Projection mapping", "technique"),
                (unused, "Unverified display", "device"),
            )
        )
        edges = (
            Edge(
                left,
                Relation.REPORTED_USE,
                unused,
                ref.classification,
                Proof("reported", ref, ClaimState.VERIFIED),
            ),
            Edge(
                left,
                Relation.DEMONSTRATES,
                right,
                ref.classification,
                Proof("projection", ref, ClaimState.VERIFIED),
            ),
        )
        catalog = Catalog()
        self.addCleanup(catalog.close)
        catalog.replace(
            Snapshot("graph-v1", "1" * 64, known, (), edges),
            expected_generation=0,
            store_allowed=lambda _: True,
        )
        gates = Access(
            lambda _: True, lambda _: True, lambda _: True, lambda _: True, lambda _: True
        )
        view = catalog.read(gates, as_of=date(2026, 1, 1))
        binding = ProductionBinding(clip.source, clip.production_kind, clip.production_id, ref)
        self.assertFalse(catalogue_claims(view, clip))
        self.assertFalse(catalogue_claims(view, clip, replace(binding, production_id="unrelated")))
        claims = catalogue_claims(view, clip, binding)
        self.assertEqual(
            [(claim.facet, claim.span.start_ms) for claim in claims], [("technique/mapping", 8000)]
        )
        result = search(
            self.index,
            (clip,),
            Query(facets=("technique/mapping",)),
            self.authority,
            catalogue_claims=lambda active: catalogue_claims(view, active, binding),
        )
        self.assertEqual(result.hits[0].clip_id, "facade")
        self.assertEqual(result.hits[0].reasons[0].channel, "facet")
        self.assertEqual(result.hits[0].reasons[0].scope, "production_context")
        view = catalog.read(replace(gates, edge_allowed=lambda _: False), as_of=date(2026, 1, 1))
        result = search(
            self.index,
            (clip,),
            Query(facets=("technique/mapping",)),
            self.authority,
            catalogue_claims=lambda active: catalogue_claims(view, active, binding),
        )
        self.assertFalse(result.hits)
