from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest

from vjstv.contracts import Decision, EvidenceRef, Visibility
from vjstv.programming.curation import Appearance, Block, Candidate, ChannelPolicy, Kind, Programmer, Request, Scope
from vjstv.rights import RenditionRights, Rightsholder, RightsAction, RightsLayer, RightsScope, RightsTerm, RightsUse
from vjstv.rights_policy import RightsEngine, RightsPolicy


NOW = datetime(2027, 2, 1, tzinfo=timezone.utc)
SCOPE = Scope("synthetic-vjstv", "curator")
ROOT = Path(__file__).with_name("fixtures") / "programming"
ORIGIN = {"mosaic": "FR", "fragments": "DE", "spectrum": "GB", "flow": "US", "rio": "BR", "iris": "JP",
          "old-replay": "FR", "premiere": "NL", "uncaptioned": "PL", "regional": "CA"}


def proof(key):
    return EvidenceRef(key, "fixture-r1", "fixture/editorial-programming", Visibility.PUBLIC, True)


def dataset():
    scope = ["channel-1", "channel-2", "channel-3"]
    policies = tuple(ChannelPolicy(
        name, territory, ("visual",), ("en",), ("high-risk-flash",), 86400, 2, 600, 2, 20, proof(name)
    ) for name, territory in zip(scope, ("FR", "GB", "US")))
    candidates = []
    terms, profiles = [], []
    for index, (edition, region) in enumerate(ORIGIN.items(), 1):
        uses = tuple(
            RightsUse(RightsScope("synthetic-network", edition, f"rendition-{edition}", "media-r1",
                                  f"/offline/broadcast/{rule.channel}", RightsAction.BROADCAST, "broadcast_schedule"),
                      rule.territory, "bundle-r1")
            for rule in policies
        )
        holder = Rightsholder(RightsLayer.CREATOR, f"creator-{edition}")
        for use in uses:
            terms.append(RightsTerm(
                holder, use.scope, f"permission-{edition}-{use.territory}", "term-r1", Decision.ALLOW,
                frozenset({"FR"} if edition == "regional" else {use.territory}), NOW - timedelta(days=1),
                NOW - timedelta(seconds=1) if edition == "old-replay" else NOW + timedelta(days=2),
                (proof(f"rights-{edition}-{use.territory}"),),
            ))
        profiles.append(RenditionRights(edition, f"rendition-{edition}", "media-r1", (holder,),
                                        frozenset(set(RightsLayer) - {RightsLayer.CREATOR}), (proof(f"asset-{edition}"),)))
        candidates.append(Candidate(
            edition, "media-r1", f"asset-{edition}", f"{index:064x}",
            f"project-{edition}", (f"artist-{edition}",), (f"technique-{edition}",), region, ("visual", "projection"),
            600, None if edition == "uncaptioned" else ("en",), (), uses, (proof(f"meta-{edition}"),),
            NOW + timedelta(minutes=10) if edition == "premiere" else None,
        ))
    blocks = []
    for channel in scope:
        for index in range(3):
            kind, fixed, disclosure = Kind.ORGANIC, None, None
            if channel == "channel-1" and index == 1:
                kind, fixed = Kind.PREMIERE, "premiere"
            elif channel == "channel-2" and index == 1:
                kind, fixed = Kind.PROTECTED, "flow"
            elif channel == "channel-3" and index == 2:
                kind, disclosure = Kind.SPONSORED, "sponsored"
            key = f"{channel}-block-{index + 1}"
            blocks.append(Block(key, channel, NOW + timedelta(minutes=index * 10),
                                NOW + timedelta(minutes=(index + 1) * 10), kind, ("projection",), fixed, disclosure,
                                proof(key)))
        for index, hour in enumerate((12, 18), 4):
            key = f"{channel}-block-{index}"
            start = NOW + timedelta(hours=hour)
            blocks.append(Block(key, channel, start, start + timedelta(minutes=10), Kind.ORGANIC,
                                ("projection",), None, None, proof(key)))
    return (tuple(candidates), Request(policies, tuple(blocks)),
            RightsPolicy(1, "bundle-r1", tuple(profiles), tuple(terms)))


def fixture_request(data):
    _, _, rights = dataset()
    return tuple(Candidate.parse(row) for row in data["candidates"]), Request(
        tuple(ChannelPolicy.parse(row) for row in data["policies"]), tuple(Block.parse(row) for row in data["blocks"])
    ), rights


class Fixture:
    def __init__(self, *, from_fixture=False, beam_width=40):
        if from_fixture:
            self.data = json.loads((ROOT / "editorial-day.v1.json").read_text())
            self.candidates, self.request, self.snapshot = fixture_request(self.data)
        else:
            self.candidates, self.request, self.snapshot = dataset()
        self.head = self.snapshot.head
        self.withdrawn = set()
        self.loaded = 0
        self.programmer = Programmer(
            RightsEngine(lambda: self.snapshot, lambda: self.head,
                         admit_evidence=lambda ref, use: ref.evidence_id not in self.withdrawn,
                         verify_consent_review=lambda *_: False),
            load=self.load, authorize=lambda scope, channel, territory: scope == SCOPE,
            evidence_current=lambda _, ref: ref.evidence_id not in self.withdrawn,
            rendition_current=lambda _, row, channel: row.edition not in self.withdrawn, beam_width=beam_width,
        )

    def load(self, scope):
        self.loaded += 1
        return self.candidates


class ProgrammingTests(unittest.TestCase):
    def test_incompatible_or_unknown_technical_metadata_requires_review(self):
        fixture = Fixture()
        block = fixture.request.blocks[0]
        channel = replace(fixture.request.policy[0], technical_capabilities=("sdi",))
        request = Request((channel,), (block,))
        candidate = fixture.candidates[0]
        self.assertEqual(candidate.edition, "mosaic")
        for requirements in (None, ("immersive-audio",)):
            with self.subTest(requirements=requirements):
                fixture.candidates = (replace(candidate, technical_requirements=requirements),)
                result = fixture.programmer.plan(SCOPE, request, manual={block.id: candidate.edition})
                self.assertEqual(result["blocks"][0]["reasons"], ["technical_compatibility_unverified"])
        fixture.candidates = (replace(candidate, technical_requirements=("sdi",)),)
        result = fixture.programmer.plan(SCOPE, request, manual={block.id: candidate.edition})
        self.assertEqual(result["blocks"][0]["edition"], "mosaic")

    def test_three_channels_rights_and_manual_baseline(self):
        f = Fixture(from_fixture=True)
        desired = f.programmer.plan(SCOPE, f.request, withdrawn=("premiere",))
        manual = f.programmer.plan(SCOPE, f.request, manual=f.data["manual"], withdrawn=("premiere",))
        self.assertEqual(len(desired["metrics"]), 3)
        self.assertGreater(sum(item["proposed_organic_seconds"] for item in desired["metrics"]),
                           sum(item["proposed_organic_seconds"] for item in manual["metrics"]))
        by_id = {row["id"]: row for row in manual["blocks"]}
        self.assertIn("rights_unavailable", by_id["channel-1-block-1"]["reasons"])
        self.assertIn("territory_excluded", by_id["channel-2-block-1"]["reasons"])
        self.assertEqual(by_id["channel-3-block-3"]["status"], "reserved_sponsorship")
        self.assertIsNone(by_id["channel-3-block-3"]["edition"])

    def test_withdrawn_premiere_safe_fallback_and_protected_slots(self):
        f = Fixture(from_fixture=True)
        block_id = "channel-1-block-2"
        result = f.programmer.replacement(SCOPE, f.request, f.data["manual"], block_id, proof("cancelled-premiere"),
                                          withdrawn=("premiere",))
        row = result["replacement"]
        self.assertEqual(result["status"], "replacement_for_human_review")
        self.assertEqual(row["kind"], "organic")
        self.assertNotEqual(row["edition"], "premiere")
        self.assertEqual(row["planned_play_seconds"], 600)
        self.assertEqual(f.programmer.replacement(SCOPE, f.request, f.data["manual"], "channel-2-block-2",
                                                  proof("interruption"))["status"], "review_required")
        f.candidates = tuple(p for p in f.candidates if p.edition == "uncaptioned")
        self.assertIsNone(f.programmer.replacement(SCOPE, f.request, f.data["manual"], block_id,
                                                   proof("interruption"))["replacement"])

    def test_repeat_artist_cap_and_reserved_editorial_anchor(self):
        f = Fixture(beam_width=1)
        policy = replace(f.request.policy[1], repeat_cap=1, artist_cap=1)
        f.request = replace(f.request, policy=(f.request.policy[0], policy, f.request.policy[2]))
        result = f.programmer.plan(SCOPE, f.request, manual={"channel-2-block-1": "flow", "channel-2-block-3": "flow"})
        rows = {row["id"]: row for row in result["blocks"]}
        self.assertEqual(rows["channel-2-block-2"]["edition"], "flow")
        self.assertIn("repeat_limit", rows["channel-2-block-1"]["reasons"])
        self.assertIn("repeat_limit", rows["channel-2-block-3"]["reasons"])
        f.request = replace(f.request, history=(Appearance("mosaic", "channel-1", ("artist-mosaic",),
                                                          NOW - timedelta(minutes=30), NOW - timedelta(minutes=20),
                                                          proof("history")),))
        f.withdrawn.add("history")
        rows = f.programmer.plan(SCOPE, f.request, manual={"channel-1-block-1": "mosaic"})
        self.assertIn("appearance_history_unavailable", rows["blocks"][0]["reasons"])

    def test_policy_access_precedes_catalogue_and_rights_revocation_blocks_a_repeat(self):
        f = Fixture()
        with self.assertRaises(PermissionError):
            f.programmer.plan(Scope("another-tenant", "curator"), f.request)
        self.assertEqual(f.loaded, 0)
        f.head = replace(f.snapshot, generation=2).head
        result = f.programmer.plan(SCOPE, f.request, manual={"channel-1-block-1": "mosaic"})
        self.assertIn("rights_unavailable", result["blocks"][0]["reasons"])

    def test_spend_changes_never_reach_organic_inputs(self):
        f = Fixture(from_fixture=True)
        original = f.programmer.plan(SCOPE, f.request, withdrawn=("premiere",))
        variant = {**f.data, "sponsor_spend": {"edition": "uncaptioned", "minor_units": 9000000}}
        f.candidates, request, _ = fixture_request(variant)
        self.assertEqual(f.programmer.plan(SCOPE, request, withdrawn=("premiere",)), original)

    def test_premiere_cannot_be_advanced_and_can_be_scheduled_at_its_approved_time(self):
        f = Fixture()
        rows = {row["id"]: row for row in f.programmer.plan(
            SCOPE, f.request, manual={"channel-1-block-1": "premiere"}
        )["blocks"]}
        self.assertIn("premiere_window_unavailable", rows["channel-1-block-1"]["reasons"])
        self.assertEqual(rows["channel-1-block-2"]["edition"], "premiere")
        self.assertEqual(rows["channel-1-block-2"]["kind"], "premiere")

    def test_missing_caption_metadata_triggers_review(self):
        f = Fixture()
        body = f.programmer.plan(SCOPE, f.request, manual={"channel-1-block-1": "uncaptioned"})
        self.assertIn("required_captions_missing", body["blocks"][0]["reasons"])
