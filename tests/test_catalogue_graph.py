from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from vjstv.catalog import Access, Catalog, InvalidSnapshot
from vjstv.catalog.contracts import Key, Kind, Snapshot, Specification
from vjstv.contracts import ContractError, EvidenceRef, Visibility
from vjstv.identity import IdentityAccess, IdentityIndex
from vjstv.identity.contracts import ClaimState, IdentitySnapshot
from vjstv.identity.review import ReviewChange, ReviewJournal
from vjstv.studios import ProductionAccess, ProductionIndex

FIXTURES = Path(__file__).parent / "fixtures"
DAY = date(2026, 1, 1)


def fixture(name):
    return json.loads((FIXTURES / f"{name}.v1.json").read_bytes())


class CatalogueTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "catalogue.sqlite"
        self.catalog = Catalog(self.database)
        self.addCleanup(self.catalog.close)
        self.denied = set()
        self.hidden = set()
        self.approved = set()
        self.identity = IdentitySnapshot.parse(fixture("creative-identities"))
        self.journal = ReviewJournal(
            ":memory:",
            self.identity,
            review_verified=lambda row: row.digest in self.approved,
            evidence_allowed=self.evidence_allowed,
        )
        self.addCleanup(self.journal.close)
        self.production = ProductionIndex.parse(self.identity, fixture("creative-production"))
        self.snapshot = Snapshot.parse(fixture("audiovisual-graph"))

    def evidence_allowed(self, ref):
        return ref.evidence_id not in self.denied

    def creative(self, day=DAY, public=True):
        identities = IdentityIndex(self.identity, self.journal).view(
            IdentityAccess(lambda _: True, self.evidence_allowed, public), as_of=day
        )

        def restriction(row):
            return self.evidence_allowed(row.proof.evidence)

        return self.production.view(
            identities,
            ProductionAccess(
                lambda _: True, lambda _: True, lambda _: True, restriction, restriction
            ),
        )

    def access(self, *, public=True):
        return Access(
            node_allowed=lambda row: row.key not in self.hidden,
            alias_allowed=lambda _: True,
            edge_allowed=lambda _: True,
            evidence_allowed=self.evidence_allowed,
            creative_allowed=lambda _: True,
            restriction_allowed=lambda row: self.evidence_allowed(row.proof.evidence),
            public=public,
        )

    def import_graph(self):
        return self.catalog.replace(
            self.snapshot, expected_generation=0, store_allowed=self.evidence_allowed
        )

    def graph(self, day=DAY):
        return self.catalog.read(self.access(), as_of=day, creative=self.creative(day))


class CatalogueGraphTests(CatalogueTestCase):
    def test_persistent_idempotent_import_and_cross_collection_citations(self):
        receipt = self.import_graph()
        reordered = replace(self.snapshot, edges=tuple(reversed(self.snapshot.edges)))
        second = self.catalog.replace(
            reordered, expected_generation=0, store_allowed=self.evidence_allowed
        )
        self.assertTrue(receipt.changed)
        self.assertFalse(second.changed)
        self.assertEqual(receipt.digest, second.digest)
        self.assertEqual(receipt.stored.nodes, len(self.snapshot.nodes))

        reloaded = Catalog(self.database)
        self.addCleanup(reloaded.close)
        graph = reloaded.read(self.access(), as_of=DAY, creative=self.creative())
        paths = graph.paths(Key(Kind.PERSON, "artist-aurora-a"), Key(Kind.VENUE, "venue-1"))
        route = next(
            path
            for path in paths
            if [link.relation for link in path] == ["credited_on", "programmed_at", "held_at"]
        )
        self.assertEqual(
            [link.evidence.source_revision for link in route],
            ["production-v1", "graph-fixture-v1", "graph-fixture-v1"],
        )
        self.assertTrue(all(graph.nodes[link.target].proof.evidence.reviewed for link in route))
        recorded = graph.paths(Key(Kind.RECORDING, "recording-1"), Key(Kind.VENUE, "venue-1"))
        self.assertEqual(
            [link.relation for link in recorded[0]], ["recording_of", "programmed_at", "held_at"]
        )
        self.assertLess(graph.coverage.nodes, receipt.stored.nodes)

    def test_atomic_dangling_cycle_duplicate_and_invalid_specification(self):
        self.import_graph()
        edge = self.snapshot.edges[0]
        replacement = replace(edge, target=Key(Kind.PROJECT, "missing"))
        city = next(node for node in self.snapshot.nodes if node.key.id == "city-1")
        city2 = replace(
            city, key=Key(Kind.LOCATION, "city-2"), proof=replace(city.proof, claim_id="city-2")
        )
        located = next(row for row in self.snapshot.edges if row.relation == "located_in")
        a_to_b = replace(
            located,
            source=city.key,
            target=city2.key,
            proof=replace(located.proof, claim_id="cycle-a"),
        )
        b_to_a = replace(
            a_to_b,
            source=city2.key,
            target=city.key,
            proof=replace(located.proof, claim_id="cycle-b"),
        )
        invalid = replace(
            self.snapshot,
            revision="invalid",
            nodes=(*self.snapshot.nodes, city, city2),
            edges=(*self.snapshot.edges, replacement, a_to_b, b_to_a),
        )
        with self.assertRaises(InvalidSnapshot) as caught:
            self.catalog.replace(
                invalid, expected_generation=1, store_allowed=self.evidence_allowed
            )
        self.assertEqual(
            {issue.code for issue in caught.exception.diagnostics},
            {"duplicate_entity", "duplicate_claim", "dangling_edge", "hierarchy_cycle"},
        )
        self.assertEqual(self.graph().revision, "graph-fixture-v1")
        with self.assertRaises(ContractError):
            Specification("frame_rate", 60, "px")
        with self.assertRaises(ContractError):
            replace(edge, source=Key(Kind.SOFTWARE, "missing"))

    def test_revocation_visibility_temporal_aliases_and_dispute(self):
        self.import_graph()
        historical = self.graph(date(2024, 12, 31))
        current = self.graph()
        expired = "expired-programme-slug"
        self.assertIn(expired, {row.proof.claim_id for row in historical.aliases})
        self.assertNotIn(expired, {row.proof.claim_id for row in current.aliases})
        self.assertIn("replacement-programme-slug", {row.proof.claim_id for row in current.aliases})
        self.assertNotIn(Key(Kind.CLIENT, "client-1"), current.nodes)
        self.assertNotIn(Key(Kind.SOFTWARE, "secret-tool"), current.nodes)
        valid = self.graph(date(2025, 6, 7))
        self.assertFalse(any(link.occurred_on == "2025-06-07" for link in valid.links))
        self.assertFalse(any(link.role == "creative_director" for link in current.links))
        self.assertFalse(
            any(
                link.source == Key(Kind.PERSON, "artist-aurora-b") and link.role
                for link in current.links
            )
        )
        self.denied.add("graph:node-asset-1")
        self.hidden.add(Key(Kind.EVENT_EDITION, "festival-2025"))
        after = self.graph()
        self.assertNotIn(Key(Kind.ASSET, "asset-1"), after.nodes)
        self.assertFalse(
            after.paths(Key(Kind.RECORDING, "recording-1"), Key(Kind.VENUE, "venue-1"))
        )

    def test_catalogue_tombstone_and_reused_revision_rejected(self):
        self.import_graph()
        nodes = tuple(
            replace(row, proof=replace(row.proof, state=ClaimState.WITHDRAWN))
            if row.key.id == "asset-1"
            else row
            for row in self.snapshot.nodes
        )
        replacement = replace(self.snapshot, revision="graph-fixture-v2", nodes=nodes)
        with self.assertRaises(ContractError):
            self.catalog.replace(
                replacement, expected_generation=0, store_allowed=self.evidence_allowed
            )
        self.catalog.replace(
            replacement, expected_generation=1, store_allowed=self.evidence_allowed
        )
        self.assertNotIn(Key(Kind.ASSET, "asset-1"), self.graph().nodes)
        self.assertFalse(any(link.source.id == "asset-1" for link in self.graph().links))
        with self.assertRaises(ContractError):
            self.catalog.replace(
                self.snapshot, expected_generation=2, store_allowed=self.evidence_allowed
            )
        self.assertEqual(self.graph().revision, "graph-fixture-v2")

    def test_creative_id_review_and_split_preserve_credit_sources(self):
        self.import_graph()
        a = Key(Kind.PERSON, "artist-aurora-a")
        b = Key(Kind.PERSON, "artist-import")
        evidence = EvidenceRef("review", "v1", "fixture:review", Visibility.PUBLIC, True)
        merge = ReviewChange(
            "merge",
            self.identity.digest,
            1,
            "merge",
            b.id,
            a.id,
            "reviewer",
            "ok-1",
            DAY,
            "owner_confirmation",
            (evidence,),
        )
        self.approved.add(merge.digest)
        self.journal.append(merge)
        merged = self.graph()
        self.assertNotIn(b, merged.nodes)
        [credit] = [row for row in merged.links if row.role == "developer"]
        self.assertEqual((credit.source, credit.source_identity_id), (a, b.id))
        self.hidden.add(b)
        self.assertFalse(any(row.role == "developer" for row in self.graph().links))
        self.hidden.clear()
        split = replace(
            merge,
            change_id="split",
            action="split",
            generation=2,
            approval_id="ok-2",
            basis="identity_correction",
            reverses=merge.change_id,
        )
        self.approved.add(split.digest)
        self.journal.append(split)
        [credit] = [row for row in self.graph().links if row.role == "developer"]
        self.assertEqual((credit.source, credit.source_identity_id), (b, b.id))

    def test_storage_and_read_scope_are_distinct(self):
        self.denied.add("graph:node-client-1")
        with self.assertRaises(PermissionError):
            self.import_graph()
        self.assertEqual(self.graph().coverage.nodes, 0)
        self.denied.clear()
        self.import_graph()
        with self.assertRaises(ContractError):
            self.catalog.read(self.access(), as_of=DAY, creative=self.creative(public=False))
        with self.assertRaises(ContractError):
            self.catalog.read(self.access(), as_of=date(2025, 1, 1), creative=self.creative())
        narrowed = replace(self.access(), evidence_allowed=lambda _: False)
        self.assertEqual(
            self.catalog.read(narrowed, as_of=DAY, creative=self.creative()).coverage.nodes, 0
        )

    def test_future_relationship_does_not_create_current_experience(self):
        change = next(row for row in self.snapshot.edges if row.proof.claim_id == "museum-programme-host")
        self.snapshot = replace(self.snapshot, edges=tuple(
            replace(row, occurred_on="2027-01-01") if row == change else row for row in self.snapshot.edges))
        self.import_graph()
        venue = Key(Kind.EVENT_EDITION, "festival-2025")
        museum = Key(Kind.MUSEUM, "museum-1")
        self.assertFalse(self.graph().paths(venue, museum, max_hops=1))
        [path] = self.graph(date(2027, 1, 1)).paths(venue, museum, max_hops=1)
        self.assertEqual(path[0].claim_id, "museum-programme-host")
