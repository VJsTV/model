from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import unittest

from test_digital_assets import CatalogueFixture
from vjstv.contracts import ContractError, Visibility
from vjstv.discovery.editorial import EditorialLinks, EmbedGrant, ExternalReference, Relation, Status
from vjstv.discovery.search import Discovery, Query


FIXTURE = Path(__file__).parent / "fixtures" / "discovery" / "editorial-links.v1.json"


class EditorialReferenceTests(unittest.TestCase):
    def setUp(self):
        self.catalogue = CatalogueFixture()
        self.now = self.catalogue.now
        self.row = ExternalReference.parse(json.loads(FIXTURE.read_bytes()))
        self.source = (self.row,)
        self.tombstones = {}
        self.view = Discovery(self.catalogue.catalogue, clock=lambda: self.now).search(Query("FI"))
        self.links = self.interface(lambda: self.source)

    def interface(self, read, **options):
        options.setdefault("reference_current", lambda row: row.sequence >
                           self.tombstones.get((row.namespace, row.reference_id), 0))
        return EditorialLinks(read, publishers={"vjsmag": frozenset({"mag.example"})},
                              evidence_allowed=self.catalogue.admit, clock=lambda: self.now, **options)

    def test_exact_public_article_and_research_do_not_change_core_discovery(self):
        research = replace(self.row, reference_id="research-b", relation=Relation.RESEARCH)
        self.source = (*self.source, research)
        enabled = self.links.project(self.view)
        self.assertEqual(enabled["discovery"], self.view)
        links = enabled["editorial_links"]
        self.assertEqual({row["relation"] for row in links}, {"article", "research"})
        self.assertTrue(all(row["action"] == "link" for row in links))
        self.assertEqual(ExternalReference.parse(self.row.to_wire()), self.row)
        with self.assertRaises(ContractError):
            ExternalReference.parse(self.row.to_wire() | {"allowed_action": "embed"})

    def test_absent_service_and_removed_article_preserve_core(self):
        def broken_feed():
            raise OSError("provider unavailable")

        for interface in (self.interface(None), self.interface(broken_feed)):
            self.assertEqual(interface.project(self.view),
                             {"schema_version": "1", "discovery": self.view, "editorial_links": []})
        self.source = (replace(self.row, sequence=2, status=Status.REMOVED), self.row)
        self.assertEqual(self.links.project(self.view)["editorial_links"], [])
        self.source = (replace(self.row, status=Status.UNAVAILABLE), self.row)
        self.assertEqual(self.links.project(self.view)["editorial_links"], [])

    def test_link_blocks_private_material_mismatched_subjects_and_offsite_redirects(self):
        for changed in (
            {"creator_id": "another-artist"}, {"asset_revision": "older"},
            {"status": Status.UNAVAILABLE}, {"checked_url": "https://elsewhere.example/a"},
            {"url": "https://mag.example.evil.example/a"}, {"url": "https://u@mag.example/a"},
            {"url": "https://mag.example:444/a"}, {"url": "https://mag.example/a?secret=test"},
            {"url": "https://mag.example/%2f%2fevil.example"},
            {"url": "https://mag.example/a/%2e%2e/b"}, {"url": "http://mag.example/a"},
            {"evidence": replace(self.row.evidence, classification=Visibility.RESTRICTED)},
            {"checked_at": self.now + timedelta(seconds=1)},
        ):
            with self.subTest(changed=changed):
                self.source = (replace(self.row, **changed),)
                self.assertEqual(self.links.project(self.view)["editorial_links"], [])
        self.source = (self.row,)
        self.now = self.row.expires_at
        self.assertEqual(self.links.project(self.view)["editorial_links"], [])

    def test_revoked_embed_does_not_remove_still_approved_link(self):
        grant = EmbedGrant(
            "fixture-embed-license", self.row.namespace, self.row.reference_id, self.row.sequence,
            self.row.checked_url, self.row.asset_id, self.row.asset_revision, self.row.expires_at,
            self.catalogue.evidence("embed-proof"),
        )
        self.assertFalse(self.links.may_embed(grant))
        checked = self.interface(lambda: self.source, embed_allowed=lambda ref, row: ref == grant)
        self.assertTrue(checked.may_embed(grant))
        self.catalogue.hidden.add("embed-proof")
        self.assertFalse(checked.may_embed(grant))
        self.assertEqual(len(checked.project(self.view)["editorial_links"]), 1)
        self.catalogue.hidden.clear()
        self.source = (replace(self.row, sequence=self.row.sequence + 1),)
        self.assertFalse(checked.may_embed(grant))

    def test_removed_reference_stays_hidden_after_old_snapshot_restore(self):
        self.assertEqual(len(self.links.project(self.view)["editorial_links"]), 1)
        self.tombstones[(self.row.namespace, self.row.reference_id)] = 2
        restored = self.interface(lambda: (self.row,))
        self.assertEqual(restored.project(self.view)["editorial_links"], [])

    def test_reference_revoked_during_embed_check_fails_closed(self):
        grant = EmbedGrant("fixture-license", self.row.namespace, self.row.reference_id,
                           self.row.sequence, self.row.checked_url, self.row.asset_id,
                           self.row.asset_revision, self.row.expires_at, self.catalogue.evidence("embed"))

        def revoke(_, row):
            self.tombstones[(row.namespace, row.reference_id)] = row.sequence
            return True

        links = self.interface(lambda: (self.row,), embed_allowed=revoke)
        self.assertFalse(links.may_embed(grant))
        self.assertEqual(links.project(self.view)["editorial_links"], [])
