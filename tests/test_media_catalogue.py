import copy
from fractions import Fraction
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from vjstv.contracts import ContractError, EvidenceRef
from vjstv.media_catalog import Catalogue, WebsiteVideoClaims

FIXTURE = Path(__file__).parent / "fixtures/media-catalogue.v1.json"


class MediaCatalogueTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads(FIXTURE.read_bytes())

    def test_roundtrip_unknowns_and_independent_provider_identity(self):
        catalogue = Catalogue.parse_bytes(FIXTURE.read_bytes())
        self.assertEqual(Catalogue.parse(json.loads(json.dumps(catalogue.to_wire()))), catalogue)
        self.assertEqual(len(catalogue.works), 1)
        self.assertEqual(len(catalogue.recordings), 2)
        first = catalogue.recordings[0]
        self.assertEqual(first.fps, Fraction(30000, 1001))
        self.assertEqual(first.format.video.frame_rate_mode, "variable")
        self.assertIsNone(first.format.audio)
        self.assertIsNone(first.recorded_on)
        self.assertFalse(first.custody)
        one = catalogue.public_playback("fixture-one", "100", allowed=lambda *_: True)
        two = catalogue.public_playback("fixture-two", "200", allowed=lambda *_: True)
        self.assertEqual(one.edition_id, two.edition_id)
        self.assertNotEqual(one.reference_id, two.reference_id)
        self.assertEqual(catalogue.performances[0].performed_on.precision, "month")

    def test_duplicate_recording_or_reference(self):
        self.raw["recordings"].append(dict(self.raw["recordings"][0]))
        with self.assertRaisesRegex(ContractError,"duplicate recording"):
            Catalogue.parse(self.raw)
        self.raw["recordings"].pop()
        self.raw["playback_references"].append({**self.raw["playback_references"][0],"reference_id":"different-id"})
        with self.assertRaisesRegex(ContractError,"duplicate provider"):
            Catalogue.parse(self.raw)

    def test_missing_parents_cycles_and_incompatible_metadata(self):
        for collection,key,value in (("editions","recording_id","absent"),("renditions","edition_id","absent"),
                                     ("editions","edit_of","short-1"),("segments","end_ms",6001),
                                     ("recordings","duration_ms",10),("editions","duration_ms",5999)):
            with self.subTest(key=key,value=value):
                copied = copy.deepcopy(self.raw)
                copied[collection][0][key] = value
                with self.assertRaises(ContractError):
                    Catalogue.parse(copied)
        self.raw["recordings"][0]["format"]["audio"] = [{"channels":6,"layout":"mono"}]
        with self.assertRaisesRegex(ContractError,"channel count"):
            Catalogue.parse(self.raw)

    def test_deleted_ancestor_and_withdrawn_grant_withhold_reference(self):
        catalogue = Catalogue.parse(self.raw)
        self.assertIsNone(catalogue.public_playback("fixture-one","100",allowed=lambda *_: False))
        self.raw["works"][0]["state"] = "deleted"
        denied = Catalogue.parse(self.raw)
        approved = Mock(return_value=True)
        self.assertIsNone(denied.public_playback("fixture-one","100",allowed=approved))
        self.assertFalse(denied.edition_active("short-1"))
        approved.assert_not_called()

    def test_checked_website_fields_roundtrip_without_storage_or_automatic_credit(self):
        source = EvidenceRef.parse(self.raw["playback_references"][0]["evidence"])
        raw = {"name":"Synthetic grid","artist":"Unresolved display label","vimeo_id":"100",
               "video_url":"https://example.invalid/fixture/100"}
        claim = WebsiteVideoClaims.from_fields(raw,source)
        self.assertEqual(claim.to_fields(),raw)
        self.assertEqual(claim.evidence.source_revision,"synthetic-v1")
        with self.assertRaises(ContractError):
            WebsiteVideoClaims.from_fields({**raw,"video_url":"https://example.invalid/clip?token=synthetic"},source)
        with self.assertRaises(ContractError):
            Catalogue.parse_bytes(b'{"schema_version":"1","schema_version":"1"}')
