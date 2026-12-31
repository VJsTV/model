from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest

from vjstv.agency.roster import (
    Availability, AvailabilitySignal, Basis, Capability, CapabilityKind, CreditPin, FeeBand, Identity,
    PortfolioClip, Preferences, Profile, ProfileRegister, Representation, Roster, TalentKind, TalentRequest,
    ViewField,
)
from vjstv.contracts import ContractError, EvidenceRef, Visibility, require_version
from vjstv.media import Segment


FIXTURE = Path(__file__).parent / "fixtures" / "talent" / "roster.v1.json"


def proof(key):
    return EvidenceRef(key, "fixture-r1", "fixture/private", Visibility.PRIVATE, True)


class RosterTests(unittest.TestCase):
    def setUp(self):
        raw = json.loads(FIXTURE.read_bytes())
        require_version(raw["schema_version"])
        self.now = datetime.fromisoformat(raw["clock"])
        self.tenant, self.artist, self.studio = (raw[name] for name in ("tenant", "artist", "studio"))
        self.manager, self.client = raw["manager"], raw["client"]
        self.register = ProfileRegister()
        artist_credit = CreditPin("artist-credit", self.artist, "vj", "artist-project", proof("artist-credit"))
        studio_credit = CreditPin("studio-credit", self.studio, "production_studio", "studio-project",
                                  proof("studio-credit"))
        self.identities = {
            self.artist: Identity(self.artist, TalentKind.ARTIST, (proof("artist-id"),), (artist_credit,)),
            self.studio: Identity(self.studio, TalentKind.STUDIO, (proof("studio-id"),), (studio_credit,)),
        }
        artist_clip = PortfolioClip("edition-a", Segment("segment-a", "recording-a", 0, 1000),
                                    "artist-project", "artist-credit", proof("segment-a"))
        studio_clip = PortfolioClip("edition-b", Segment("segment-b", "recording-b", 2000, 4000),
                                    "studio-project", "studio-credit", proof("segment-b"))
        ends = self.now + timedelta(days=14)
        scope = Representation(self.manager, frozenset({"FR", "JP"}), frozenset({"festival"}),
                               frozenset({"culture", "alcohol"}), self.now, ends, proof("booking-mandate"))
        self.profile = Profile(
            self.tenant, self.artist, "artist-r1", ends, proof("artist-opt-in"), (artist_clip, studio_clip), (
                Capability("mapping", CapabilityKind.TECHNIQUE, Basis.VERIFIED, proof("mapping"), "artist-credit"),
                Capability("media-server", CapabilityKind.TOOL, Basis.SELF_DECLARED, proof("tool")),
                Capability("abstract-loop", CapabilityKind.FORMAT, Basis.INFERRED, proof("tag")),
            ), (scope,), Preferences("FR", frozenset({"FR", "JP"}), True, frozenset({"festival"}),
                                      frozenset({"alcohol"}), proof("preferences")),
            (FeeBand(**raw["rate"], evidence=proof("fee")),),
        )
        self.register.record(self.profile, expected=None)
        self.register.record(replace(self.profile, subject_id=self.studio, revision="studio-r1",
                                     portfolios=(studio_clip,), capabilities=()), expected=None)
        self.request = TalentRequest(self.tenant, self.manager, raw["project"], self.artist, self.manager,
                                     "JP", "festival", self.now + timedelta(days=1),
                                     self.now + timedelta(days=2), "culture")
        self.signal = AvailabilitySignal(Availability.AVAILABLE, self.now, self.now + timedelta(hours=4),
                                         (proof("availability"),))
        self.manager_access = True
        self.hidden = set()
        self.segments = True
        self.roster = Roster(
            self.register.read, self.identities.get, access=lambda request, name: (
                request.tenant_id == self.tenant and request.project_id == raw["project"] and (
                    request.principal == self.manager and self.manager_access
                    or request.principal == self.client and name in {ViewField.FIT, ViewField.PORTFOLIO}
                )
            ),
            evidence_allowed=lambda _, ref: ref.evidence_id not in self.hidden,
            segment_allowed=lambda *_: self.segments, availability=lambda _: self.signal,
            clock=lambda: self.now,
        )

    def view(self, request=None, fields=frozenset(ViewField)):
        return self.roster.view(request or self.request, fields)

    def test_explicit_studio_credit_does_not_transfer_to_individual(self):
        artist = self.view()["fields"]["portfolio"]
        studio = self.view(replace(self.request, subject_id=self.studio))["fields"]["portfolio"]
        self.assertEqual([row["credit_id"] for row in artist["clips"]], ["artist-credit"])
        self.assertEqual([row["credit_id"] for row in studio["clips"]], ["studio-credit"])
        self.assertEqual({row["basis"] for row in artist["capabilities"]}, set(Basis))
        self.segments = False
        self.assertEqual(self.view()["fields"]["portfolio"]["clips"], [])

    def test_client_projection_contains_neither_private_rates_nor_preferences(self):
        manager = self.view()
        self.assertEqual(manager["fields"]["fees"][0]["maximum_minor"], 80000)
        client = self.view(replace(self.request, principal=self.client))
        self.assertEqual(set(client["fields"]), {"fit", "portfolio"})
        self.assertEqual(client["fields"]["fit"]["result"], "eligible_for_review")
        for false_scope in ({"tenant_id": "other"}, {"project_id": "other"}, {"subject_id": "guess"}):
            self.assertIsNone(self.view(replace(self.request, **false_scope)))
        self.manager_access = False
        self.assertIsNone(self.view())

    def test_expired_or_missing_availability_has_no_positive_fit_inference(self):
        self.now += timedelta(hours=4)
        self.assertEqual(self.view()["fields"]["availability"]["status"], "needs_confirmation")
        self.assertEqual(self.view()["fields"]["fit"]["result"], "needs_confirmation")
        self.signal = None
        self.assertEqual(self.view()["fields"]["fit"]["result"], "needs_confirmation")

    def test_mandate_territory_brand_and_window_are_binding(self):
        for changed in (
            {"country": "GB"}, {"brand_category": "alcohol"}, {"brand_category": "unscoped"},
            {"manager_id": "different"}, {"ends_at": self.now + timedelta(days=15)},
        ):
            with self.subTest(changed=changed):
                self.assertEqual(self.view(replace(self.request, **changed))["fields"]["fit"]["result"],
                                 "not_suitable")
        self.hidden.add("booking-mandate")
        self.assertEqual(self.view()["fields"]["fit"]["result"], "not_suitable")

    def test_correction_and_opt_out_require_current_revision_and_discard_projection(self):
        revised = replace(self.profile, revision="artist-r2", fee_bands=())
        self.register.record(revised, expected="artist-r1")
        self.assertEqual(self.view()["fields"]["fees"], [])
        receipt = self.register.withdraw(self.tenant, self.artist, "artist-r3", expected="artist-r2")
        self.assertEqual((receipt.revision, receipt.action), ("artist-r3", "withdrawn"))
        self.assertIsNone(self.view())
        with self.assertRaises(ContractError):
            self.register.record(self.profile, expected="artist-r3")
        with self.assertRaises(ContractError):
            self.register.record(replace(self.profile, revision="artist-r4"), expected="artist-r3")

    def test_credit_withdrawal_and_unresolved_identity_are_rechecked(self):
        self.hidden.add("artist-credit")
        portfolio = self.view()["fields"]["portfolio"]
        self.assertFalse(portfolio["clips"])
        self.assertNotIn("mapping", {row["id"] for row in portfolio["capabilities"]})
        self.identities.pop(self.artist)
        self.assertIsNone(self.view())
