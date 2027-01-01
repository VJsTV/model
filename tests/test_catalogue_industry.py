from dataclasses import replace
from unittest.mock import Mock

from test_catalogue_graph import CatalogueTestCase, DAY
from test_digital_assets import CatalogueFixture
from vjstv.catalog.contracts import Key, Kind
from vjstv.catalog.licensed import AssetPin, licensed_access
from vjstv.catalog.recommend import Skill, find_creative_teams, related_projects
from vjstv.catalog.search import Query, discover
from vjstv.catalog.semantic import BrokerTextSimilarity, SemanticResult
from vjstv.rights import RightsAction
from vjstv.discovery.assets import Use
from vjstv.studios import Role


class IndustryDiscoveryTests(CatalogueTestCase):
    def setUp(self):
        super().setUp()
        self.import_graph()
        self.scope = {"catalog": self.catalog, "access": self.access(), "as_of": DAY, "creative": self.creative()}

    def test_scoped_studio_and_architectural_projection_experience(self):
        studios = discover(query=Query("large-scale installations", Kind.STUDIO), **self.scope)
        self.assertEqual({hit.key.id for hit in studios.hits}, {"studio-a", "studio-b"})
        self.assertTrue(all(any(link.relation == "part_of_project" for link in path.links)
                            for hit in studios.hits for path in hit.experience))
        features = (Key(Kind.TECHNIQUE, "mapping-1"), Key(Kind.CAPABILITY, "real-time"))
        artists = discover(query=Query("Architectural projection mapping", features=features), **self.scope)
        self.assertTrue(artists.hits)
        self.assertTrue(all({path.feature for path in hit.experience} == set(features) for hit in artists.hits))
        self.denied.add("graph:installation-scale")
        self.assertFalse(discover(query=Query("large-scale installations", Kind.STUDIO), **self.scope).hits)

    def test_related_projects_are_cited_on_both_sides(self):
        anchor = Key(Kind.PROJECT, "project-1")
        [project] = related_projects(anchor=anchor, **self.scope)
        self.assertEqual(project.key.id, "project-2")
        self.assertEqual(project.techniques, (Key(Kind.TECHNIQUE, "tracking-1"),))
        self.assertIn("graph:project-2-tracking", {ref.evidence_id for ref in project.evidence})
        self.assertTrue(any("installation-1" in ref.evidence_id for ref in project.evidence))
        self.denied.add("graph:project-2-tracking")
        self.assertFalse(related_projects(anchor=anchor, **self.scope))

    def test_distinct_people_with_verified_complementary_roles(self):
        graphics = Skill(Role.DEVELOPER, Key(Kind.CAPABILITY, "real-time"))
        projection = Skill(Role.PROJECTION_MAPPING_SPECIALIST, Key(Kind.TECHNIQUE, "mapping-1"))
        audio = Skill(Role.AUDIOVISUAL_TECHNICIAN, Key(Kind.CAPABILITY, "real-time"))
        [team] = find_creative_teams(skills=(projection, graphics), **self.scope)
        self.assertEqual(team.shared_production, Key(Kind.PERFORMANCE, "performance-1"))
        self.assertEqual([row.person.id for row in team.members], ["artist-near", "artist-import"])
        self.assertTrue(all(row.path.evidence for row in team.members))
        self.assertFalse(find_creative_teams(skills=(projection, graphics, audio), **self.scope))
        self.denied.add("e:performance-dev")
        self.assertFalse(find_creative_teams(skills=(projection, graphics), **self.scope))

    def test_semantic_cold_start_and_revocation_without_embedding_private_or_denied_rows(self):
        key = Key(Kind.PERSON, "artist-import")
        proof = CatalogueFixture.evidence("approved-embedder")
        digest = "sha256:" + "a" * 64
        seen = []

        def infer(request):
            seen.append(request["prompt"])
            selected = request["prompt"] in {"new practitioner", "Fold Pattern"}
            return {"status": "completed", "model_digest": digest, "output": [1.0, 0.0] if selected else [0.0, 1.0]}

        router = Mock()
        router.infer.side_effect = infer
        embedding = BrokerTextSimilarity(router, digest, proof, lambda text: text == "new practitioner",
                                         self.evidence_allowed, dimensions=2)
        query = Query("new practitioner")
        self.assertFalse(discover(query=query, **self.scope).hits)
        [hit] = discover(query=query, semantic=embedding, **self.scope).hits
        self.assertEqual(hit.key, key)
        self.assertEqual(hit.semantic_model, digest)
        self.assertIn(proof, hit.evidence)
        self.hidden.add(key)
        seen.clear()
        self.assertFalse(discover(query=query, semantic=embedding, **self.scope).hits)
        self.assertNotIn("Fold Pattern", seen)
        self.hidden.clear()
        self.denied.add(proof.evidence_id)
        seen.clear()
        self.assertFalse(discover(query=query, semantic=embedding, **self.scope).hits)
        self.assertFalse(seen)

    def test_semantic_scores_cannot_override_a_required_verified_path(self):
        proof = CatalogueFixture.evidence("approved-embedder")
        borrower = Key(Kind.PERSON, "artist-aurora-b")

        def guess(_, candidates):
            self.assertNotIn(borrower, {row.key for row in candidates})
            return SemanticResult("sha256:" + "a" * 64, proof, ((borrower, 1.0),))

        result = discover(query=Query("fulldome projection", feature=Key(Kind.CAPABILITY, "fulldome")),
                          semantic=guess, **self.scope)
        self.assertTrue(result.hits)
        self.assertNotIn(borrower, {hit.key for hit in result.hits})
        self.assertTrue(all(hit.semantic_model is None for hit in result.hits))

    def test_asset_preview_and_commercial_permission_recheck_exact_release(self):
        fixture = CatalogueFixture()
        asset_id = fixture.asset.asset_id
        pins = (AssetPin(asset_id, f"node-{asset_id}", fixture.pack.slug, fixture.asset.revision),)
        query = Query(asset_id, Kind.ASSET)

        def hits(territory, **options):
            access = licensed_access(self.scope["access"], fixture.catalogue, territory, pins, **options)
            return discover(query=query, **(self.scope | {"access": access})).hits

        self.assertEqual([hit.key.id for hit in hits("FI")], [asset_id])
        self.assertFalse(hits("GB"))
        permit = fixture.catalogue.authorize(fixture.request(Use.PREVIEW))
        use = replace(permit.rights.use, scope=replace(permit.rights.use.scope, action=RightsAction.COMMERCIAL_CAMPAIGN))
        settings = {"commercial": use, "rights": fixture.engine, "clock": lambda: fixture.now}
        self.assertFalse(hits("FI", **settings))
        term = next(row for row in fixture.policy.terms if row.scope == permit.rights.use.scope)
        fixture.policy = replace(fixture.policy, generation=fixture.policy.generation + 1,
                                 terms=(*fixture.policy.terms, replace(term, scope=use.scope, agreement_id="campaign")))
        self.assertTrue(hits("FI", **settings))
        fixture.hidden.add(fixture.asset.evidence.evidence_id)
        self.assertFalse(hits("FI", **settings))
        self.assertFalse(hits("FI"))

    def test_small_positive_cosine_does_not_create_a_discovery_hit(self):
        proof = CatalogueFixture.evidence("approved-embedder")
        digest = "sha256:" + "a" * 64
        router = Mock()
        router.infer.side_effect = lambda request: {
            "status": "completed", "model_digest": digest,
            "output": [1.0, 0.0] if request["prompt"] == "new practitioner" else [0.1, 0.995],
        }
        semantic = BrokerTextSimilarity(router, digest, proof, lambda _: True,
                                       self.evidence_allowed, dimensions=2)
        self.assertFalse(discover(query=Query("new practitioner"), semantic=semantic, **self.scope).hits)
