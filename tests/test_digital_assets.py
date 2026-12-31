from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import unittest

from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility, require_version
from vjstv.discovery.assets import (
    AccessDenied, Asset, Catalogue, Compatibility, Inventory, Kind, ObjectSpec, Pack, Request,
    State, Technical, Use,
)
from vjstv.rights import (
    RenditionRights, Rightsholder, RightsAction, RightsLayer, RightsScope, RightsTerm,
)
from vjstv.rights_policy import RightsEngine, RightsPolicy


FIXTURE = Path(__file__).parent / "fixtures" / "discovery" / "asset-release.v1.json"


@dataclass(frozen=True)
class TestEntitlement:
    entitlement_id: str
    product_id: str
    license_revision: str
    expires_at: datetime


class CatalogueFixture:
    def __init__(self):
        raw = json.loads(FIXTURE.read_bytes())
        require_version(raw["schema_version"])
        self.now = datetime.fromisoformat(raw["clock"])
        self.expiry = self.now + timedelta(hours=1)
        self.bytes = {f"object-{key}": value.encode() for key, value in raw["test_objects"].items()}
        fields = raw["asset"]
        self.asset = Asset(
            fields["id"], "asset-r1", fields["creator"], fields["edition"], fields["title"],
            fields["description"], Kind.LOOP,
            Technical("mov", "prores", (1920, 1080), 4000, (30000, 1001), None, True,
                      (Compatibility("vj-tool", (2, 0, 0), (3, 0, 0)),)),
            self.evidence(fields["id"]), self.obj("master"), self.obj("preview"), tuple(fields["themes"]),
        )
        self.pack = Pack(raw["pack_id"], raw["slug"], raw["release"], raw["license_revision"],
                         raw["agreement_revision"], raw["price_minor"], raw["currency"], (self.asset,))
        self.result = TestEntitlement("entitlement-1", self.pack.product_id, self.pack.license_revision,
                                      self.now + timedelta(minutes=5))
        self.current = True
        self.hidden = set()
        self.select((self.pack,))
        self.engine = RightsEngine(lambda: self.policy, lambda: self.policy.head,
                                   admit_evidence=lambda ref, use: self.admit(ref),
                                   verify_consent_review=lambda _: False)
        self.catalogue = Catalogue(lambda: self.inventory, self.engine, self.admit,
                                   licensee_id="tv-catalogue", clock=lambda: self.now, commerce=self)

    @staticmethod
    def evidence(key):
        return EvidenceRef(key, "evidence-r1", "fixture/public", Visibility.PUBLIC, True)

    def admit(self, ref):
        return ref.evidence_id not in self.hidden

    def obj(self, kind, value=None):
        value = value if value is not None else self.bytes[f"object-{kind}"]
        return ObjectSpec(f"object-{kind}", f"rendition-{kind}", "object-r1", sha256(value).hexdigest(),
                          len(value))

    def select(self, packs, excluded=frozenset()):
        self.inventory = Inventory(packs)
        profiles, terms = [], []
        for pack in packs:
            for asset in pack.assets:
                holder = Rightsholder(RightsLayer.CREATOR, asset.creator_id)
                for use, blob, action in (
                    ("preview", asset.preview, RightsAction.VIEW),
                    ("download", asset.download, RightsAction.DOWNLOAD),
                ):
                    if blob is None or (asset.asset_id, use) in excluded:
                        continue
                    scope = RightsScope("tv-catalogue", asset.edition_id, blob.rendition_id, blob.revision,
                                        f"catalogue-{use}", action, f"digital-asset-{use}")
                    proof = self.evidence(f"{asset.asset_id}-{use}")
                    profiles.append(RenditionRights(*scope.rendition, (holder,),
                                                      frozenset(RightsLayer) - {RightsLayer.CREATOR}, (proof,)))
                    terms.append(RightsTerm(holder, scope, f"{asset.asset_id}-{use}", "term-r1",
                                            Decision.ALLOW, frozenset({"FI"}), self.now - timedelta(seconds=1),
                                            self.expiry, (proof,)))
        generation = self.policy.generation + 1 if hasattr(self, "policy") else 1
        self.policy = RightsPolicy(generation, self.pack.agreement_revision, tuple(profiles), tuple(terms))

    def read_entitlement(self, order_id, authenticated_buyer, now):
        return self.result if self.current and (order_id, authenticated_buyer) == ("order", "buyer") else None

    def request(self, use, **changes):
        request = Request(self.pack.slug, self.asset.asset_id, "FI", use,
                          "order" if use is Use.DOWNLOAD else None,
                          "buyer" if use is Use.DOWNLOAD else None)
        return replace(request, **changes)


class DigitalAssetTests(unittest.TestCase):
    def setUp(self):
        self.fixture = CatalogueFixture()
        self.catalogue = self.fixture.catalogue

    def test_preview_and_download_have_independent_rights_and_handles(self):
        f = self.fixture
        preview = self.catalogue.authorize(f.request(Use.PREVIEW))
        download = self.catalogue.authorize(f.request(Use.DOWNLOAD))
        self.assertNotEqual(preview.object.rendition_id, download.object.rendition_id)
        self.assertIsNone(preview.entitlement_id)
        self.assertEqual(download.entitlement_id, "entitlement-1")
        self.assertNotIn("object-master", json.dumps(f.asset.metadata()))
        f.select((f.pack,), {(f.asset.asset_id, "download")})
        self.catalogue.authorize(f.request(Use.PREVIEW))
        with self.assertRaises(AccessDenied):
            self.catalogue.authorize(f.request(Use.DOWNLOAD))

    def test_stale_entitlement_slug_and_buyer_never_unlock_assets(self):
        f = self.fixture
        for changes in ({"buyer_id": "wrong"}, {"slug": "other"}, {"territory": "GB"}):
            with self.subTest(changes=changes), self.assertRaises(AccessDenied):
                self.catalogue.authorize(f.request(Use.DOWNLOAD, **changes))
        f.result = replace(f.result, license_revision="old")
        with self.assertRaises(AccessDenied):
            self.catalogue.authorize(f.request(Use.DOWNLOAD))
        f.result = replace(f.result, license_revision=f.pack.license_revision)
        self.assertEqual(f.pack.product_id, replace(f.pack, agreement_revision="policy-r2").product_id)
        f.select((replace(f.pack, revision="pack-r2"),))
        with self.assertRaises(AccessDenied):
            self.catalogue.authorize(f.request(Use.DOWNLOAD))

    def test_refund_and_expiry_rechecked_after_verification(self):
        f = self.fixture
        permit = self.catalogue.authorize(f.request(Use.DOWNLOAD))

        def load_then_refund(handle):
            f.current = False
            return BytesIO(f.bytes[handle])

        with self.assertRaises(AccessDenied):
            self.catalogue.verify_object(permit, load_then_refund)
        f.current = True
        f.now = f.result.expires_at
        with self.assertRaises(AccessDenied):
            self.catalogue.authorize(f.request(Use.DOWNLOAD))

    def test_corrupt_missing_and_overlong_payload_never_receive_a_receipt(self):
        f = self.fixture
        permit = self.catalogue.authorize(f.request(Use.DOWNLOAD))
        good = f.bytes[permit.object.object_id]
        receipt = self.catalogue.verify_object(permit, lambda _: BytesIO(good))
        self.assertEqual(receipt["use"], "download")
        self.assertNotIn(permit.object.object_id, json.dumps(receipt))
        for bad in (b"", b"0" * len(good), good + b"extra"):
            with self.subTest(bad=bad), self.assertRaises(AccessDenied):
                self.catalogue.verify_object(permit, lambda _: BytesIO(bad))

    def test_unavailable_expired_and_unreviewed_records_are_not_discoverable(self):
        f = self.fixture
        self.assertEqual(len(self.catalogue.visible("FI")), 1)
        f.hidden.add(f.asset.evidence.evidence_id)
        self.assertEqual(self.catalogue.visible("FI"), ())
        f.hidden.clear()
        f.select((replace(f.pack, state=State.WITHDRAWN),))
        self.assertEqual(self.catalogue.visible("FI"), ())
        f.select((f.pack,))
        f.now = f.expiry
        self.assertEqual(self.catalogue.visible("FI"), ())
        with self.assertRaises(AccessDenied):
            self.catalogue.authorize(f.request(Use.PREVIEW))

    def test_technical_unknowns_and_compatibility(self):
        f = self.fixture
        self.assertIsNone(f.asset.technical.alpha)
        rule = f.asset.technical.compatibility[0]
        self.assertTrue(rule.supports("vj-tool", (2, 5, 0)))
        self.assertFalse(rule.supports("vj-tool", (3, 0, 0)))
        with self.assertRaises(ContractError):
            replace(f.asset, preview=f.asset.download)
        with self.assertRaises(ContractError):
            replace(f.asset, kind=Kind.SHADER, technical=Technical("glsl"))
        with self.assertRaises(ContractError):
            Inventory((f.pack, f.pack))
