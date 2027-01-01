from dataclasses import replace
from datetime import date

from test_catalogue_graph import CatalogueTestCase, DAY
from vjstv.catalog.contracts import Key, Kind
from vjstv.catalog.search import Mode, Query, discover
from vjstv.studios import Role


class CatalogueSearchTests(CatalogueTestCase):
    def search(self, query, day=DAY):
        return discover(self.catalog, query, self.access(), as_of=day, creative=self.creative(day))

    def test_graph_queries_experience_and_citations(self):
        self.import_graph()
        query = Query("artists experienced in fulldome projection")
        self.assertFalse(self.search(replace(query, mode=Mode.LEXICAL)).hits)
        found = self.search(query)
        self.assertEqual(
            {row.key.id for row in found.hits}, {"artist-aurora-a", "artist-near", "artist-import"}
        )
        for hit in found.hits:
            self.assertTrue(all(path.links[0].role for path in hit.experience))
            self.assertTrue(
                all(path.links[1].relation == "demonstrates" for path in hit.experience)
            )
            self.assertEqual(
                {ref.source_revision for ref in hit.evidence}, {"graph-fixture-v1", "production-v1"}
            )
        immersive = self.search(Query("immersive environments"))
        self.assertTrue(
            any(
                link.relation == "narrower_than"
                for path in immersive.hits[0].experience
                for link in path.links
            )
        )
        for phrase in ("interactive installations", "large-scale audiovisual productions"):
            [artist] = self.search(Query(phrase)).hits
            self.assertEqual(artist.key.id, "artist-aurora-a")

    def test_graph_rejects_contextual_false_positives_and_supports_role_filters(self):
        self.import_graph()
        for query in (
            Query("interactive installations", kind=Kind.STUDIO),
            Query("Multichannel audio system"),
            Query("laser display system"),
            Query("Synthetic lighting control"),
            Query("fulldome projection", since=date(2026, 1, 2)),
        ):
            with self.subTest(query=query):
                self.assertFalse(self.search(query).hits)
        [artist] = self.search(Query("live graphics", role=Role.VJ, since=DAY)).hits
        self.assertEqual(artist.key.id, "artist-aurora-a")
        self.assertEqual({path.links[0].role for path in artist.experience}, {"vj"})
        self.assertFalse(self.search(Query("live graphics"), day=date(2025, 12, 31)).hits)

    def test_exact_identity_namesakes_international_alias_and_literal_input(self):
        self.import_graph()
        [hit] = self.search(Query("artist-near")).hits
        self.assertTrue(hit.exact_id)
        self.assertEqual(hit.key.id, "artist-near")
        namesakes = self.search(Query("Auróra Grid")).hits
        self.assertEqual(
            {hit.key.id for hit in namesakes[:2]}, {"artist-aurora-a", "artist-aurora-b"}
        )
        [alias] = self.search(Query("オーロラ・グリッド")).hits
        self.assertEqual(alias.key.id, "artist-aurora-a")
        self.assertFalse(self.search(Query('"*": NEAR()')).hits)
        [first, *_] = self.search(Query("Fold Pattern fulldome projection")).hits
        self.assertEqual(first.key.id, "artist-import")
        self.assertIsNotNone(first.lexical_label)
        self.assertTrue(first.experience)

    def test_venue_and_festival_programme_requires_an_admitted_middle(self):
        self.import_graph()
        for phrase in ("Fixture Planetarium", "Night Light Festival"):
            self.assertEqual(len(self.search(Query(phrase)).hits), 3)
        self.hidden.add(Key(Kind.EVENT_EDITION, "festival-2025"))
        self.assertFalse(self.search(Query("Fixture Planetarium")).hits)
        self.assertFalse(self.search(Query("Night Light Festival")).hits)

    def test_evidence_revocation_and_private_terms_are_filtered_before_fts(self):
        self.import_graph()
        initial = self.search(Query("Horizon", Kind.RECORDING))
        self.assertEqual(len(initial.hits), 1)
        self.assertFalse(self.search(Query("Hidden synthetic search term", Kind.SOFTWARE)).hits)
        self.hidden.add(Key(Kind.SOFTWARE, "secret-tool"))
        self.assertEqual(initial, self.search(Query("Horizon", Kind.RECORDING)))
        feature_query = Query("audience", feature=Key(Kind.CAPABILITY, "fulldome"))
        self.assertTrue(self.search(feature_query).hits)
        self.denied.add("graph:performance-1-demonstrates-fulldome")
        self.assertFalse(self.search(feature_query).hits)
        self.denied.add("graph:node-recording-1")
        self.assertFalse(self.search(Query("Horizon", Kind.RECORDING)).hits)

    def test_institutional_credit_requires_explicit_hosting_and_visible_programme(self):
        self.import_graph()
        result = self.search(Query("Fixture Media Museum"))
        self.assertEqual(len(result.hits), 3)
        self.assertTrue(all(any(link.relation == "hosted_by" for path in hit.experience
                                for link in path.links) for hit in result.hits))
        self.assertFalse(self.search(Query("Fixture Arts Institute")).hits)
        self.denied.add("graph:museum-programme-host")
        self.assertFalse(self.search(Query("Fixture Media Museum")).hits)

    def test_withdrawal_during_ranking_retries_against_current_evidence(self):
        from unittest.mock import patch
        from vjstv.catalog import search

        self.import_graph()
        real_rank = search._rank

        def withdraw_after_rank(view, query, day):
            result = real_rank(view, query, day)
            self.denied.add("graph:performance-1-demonstrates-fulldome")
            return result

        with patch.object(search, "_rank", side_effect=withdraw_after_rank) as rank:
            self.assertFalse(self.search(Query("fulldome projection")).hits)
        self.assertEqual(rank.call_count, 2)
