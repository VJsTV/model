"""Rehearse adapters with the separately reviewed commerce, graph and retrieval fixture code."""

from dataclasses import replace
from datetime import timedelta
import json
import unittest

from test_digital_assets import CatalogueFixture
from vjstv.discovery.adapters import related_graph, timed_retrieval
from vjstv.discovery.assets import AccessDenied, Catalogue, Use
from vjstv.discovery.search import Discovery, Query


class DependencyReplay(unittest.TestCase):
    def test_paid_callback_fulfillment_and_refund(self):
        from test_commerce_simulation import callback, gate, order
        from vjstv.commerce_simulation import CommerceLedger

        fixture = CatalogueFixture()
        ledger = CommerceLedger(":memory:", gate=gate(), payment_current=lambda *_: True,
                                license_current=lambda *_: True)
        self.addCleanup(ledger.close)
        pack = fixture.pack
        placed = replace(order(), product_id=pack.product_id, license_revision=pack.license_revision,
                         amount_minor=pack.price_minor, currency=pack.currency,
                         entitlement_expires_at=fixture.now + timedelta(minutes=5))
        ledger.register_order(placed)
        terms = {name: getattr(placed, name) for name in
                 ("product_id", "license_revision", "amount_minor", "currency")}
        # The provider fixture's receipt is valid at its pinned clock.
        from test_commerce_simulation import NOW
        self.assertTrue(ledger.process_callback(callback(**terms), NOW).acknowledged)
        entitlement = ledger.fulfill_once(placed.order_id, fixture.now)
        self.assertIsNotNone(entitlement)
        self.assertEqual(ledger.fulfill_once(placed.order_id, fixture.now), entitlement)
        catalogue = Catalogue(
            lambda: fixture.inventory, fixture.engine, fixture.admit,
            licensee_id="tv-catalogue", clock=lambda: fixture.now, commerce=ledger,
        )
        request = fixture.request(Use.DOWNLOAD, order_id=placed.order_id, buyer_id=placed.buyer_id)
        self.assertEqual(catalogue.authorize(request).entitlement_id, entitlement.entitlement_id)
        self.assertTrue(ledger.process_callback(callback("refund-1", "refunded", **terms), NOW).acknowledged)
        with self.assertRaises(AccessDenied):
            catalogue.authorize(request)

    def test_graph_paths_preserve_creator_and_technique_evidence(self):
        from test_catalogue_graph import CatalogueTestCase, DAY

        graph = CatalogueTestCase()
        graph.setUp()
        self.addCleanup(graph.doCleanups)
        graph.import_graph()
        fixture = CatalogueFixture()
        asset = replace(fixture.asset, asset_id="asset-1", edition_id="edition-1")
        fixture.select((replace(fixture.pack, assets=(asset,)),))
        projection = related_graph(graph.catalog, graph.access(public=False), as_of=lambda: DAY,
                                   creative=graph.creative)
        discover = Discovery(fixture.catalogue, clock=lambda: fixture.now, graph=projection)
        result = discover.search(Query("FI", asset_id="asset-1"))
        links = result["organic"][0]["related"]
        self.assertTrue(any(link["kind"] == "technique" and link["target_id"] == "mapping-1"
                            and len(link["citations"]) >= 2 for link in links), links)
        self.assertTrue(any(link["kind"] == "artist" for link in links), links)

    def test_vector_tombstone_removes_the_preview_bound_match(self):
        from evals.av_retrieval.replay import FIXTURE, _query, corpus
        from vjstv.embeddings.index import Dependency

        pack = json.loads(FIXTURE.read_bytes())
        with corpus(pack, distractors=0) as (index, clips, authority, _, _):
            target = next(clip for clip in clips if clip.id == "facade")
            scope = target.source.rights.scope
            fixture = CatalogueFixture()
            asset = replace(
                fixture.asset, edition_id=scope.edition_id,
                preview=replace(fixture.asset.preview, rendition_id=scope.rendition_id,
                                revision=scope.rendition_revision, digest=target.source.asset_sha256),
            )
            fixture.select((replace(fixture.pack, assets=(asset,)),))
            seed = next(row for row in pack["queries"] if row["id"] == "facade")
            adapter = timed_retrieval(index, lambda: clips, authority,
                                      lambda _: _query(seed, "exact_cosine", 3))
            discover = Discovery(fixture.catalogue, clock=lambda: fixture.now, semantic=adapter)
            query = Query("FI", phrase="architectural surfaces")
            result = discover.search(query)
            reason = result["organic"][0]["reasons"][0]
            self.assertEqual((reason["clip_id"], reason["timed_ms"]), ("facade", [8000, 13000]))
            index.revocations.add(Dependency.ASSET, target.source.asset_sha256)
            self.assertEqual(discover.search(query)["organic"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
