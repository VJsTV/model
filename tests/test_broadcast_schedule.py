from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from vjstv.broadcast_schedule import (
    Asset,
    PURPOSE,
    Playlist,
    PlaylistBook,
    Programme,
    ProgrammeRights,
    wall_time,
)
from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility
from vjstv.release_policy import ReleaseManifestV2
from vjstv.rights import (
    ConsentAction,
    ConsentEvent,
    RenditionRights,
    Rightsholder,
    RightsAction,
    RightsLayer,
    RightsScope,
    RightsTerm,
    RightsUse,
)
from vjstv.rights_policy import RightsEngine, RightsPolicy

NOW = datetime(2026, 12, 31, 23, 50, tzinfo=timezone.utc)
REF = EvidenceRef("fixture-owner-review", "v1", "fixture:broadcast", Visibility.RESTRICTED, True)


class SyntheticVerifier:
    def __init__(self, manifest):
        self.body = manifest.bytes_to_sign()

    def verify(self, message, signature, signer_id):
        return (
            message == self.body
            and signature == b"fixture-verification"
            and signer_id == "fixture-signer"
        )


class PlaylistFixture(unittest.TestCase):
    def setUp(self):
        self.channels = ("ch1", "ch2", "ch3")
        self.book = PlaylistBook(self.channels)
        self.addCleanup(self.book.close)
        self.profiles, self.terms, self.bindings, self.holders = [], [], {}, {}
        self.playlists = {channel: self.playlist(channel) for channel in self.channels}
        self.policy = RightsPolicy(1, "grant-r1", tuple(self.profiles), tuple(self.terms))
        self.engine = RightsEngine(
            lambda: self.policy,
            lambda: self.policy.head,
            admit_evidence=lambda *_: True,
            verify_consent_review=lambda _: False,
        )
        self.rights = ProgrammeRights(
            self.engine, lambda asset, channel: self.bindings.get((channel, asset.id)) == asset
        )

    def programme(self, channel, name, begin, end, priority=0):
        holder = Rightsholder(RightsLayer.CREATOR, f"{channel}-{name}-creator")
        self.holders[channel, name] = holder
        scope = RightsScope(
            "fixture-studio",
            f"{channel}-{name}-edition",
            f"{name}-rendition",
            "broadcast-r1",
            f"/offline/broadcast/{channel}",
            RightsAction.BROADCAST,
            PURPOSE,
        )
        digest = {"base": "1", "event": "2", "emergency": "3", "fallback": "4"}[name] * 64
        asset = Asset(f"{channel}-{name}", digest, RightsUse(scope, "US", "grant-r1"))
        self.bindings[channel, asset.id] = asset
        self.profiles.append(
            RenditionRights(
                *scope.rendition, (holder,), frozenset(set(RightsLayer) - {holder.layer}), (REF,)
            )
        )
        self.terms.append(
            RightsTerm(
                holder,
                scope,
                f"{channel}-{name}-grant",
                "grant-r1",
                Decision.ALLOW,
                frozenset({"US"}),
                NOW - timedelta(seconds=1),
                NOW + timedelta(minutes=26),
                (REF,),
            )
        )
        return Programme(
            name, asset, NOW + timedelta(seconds=begin), NOW + timedelta(seconds=end), priority
        )

    def playlist(self, channel):
        base = self.programme(channel, "base", 0, 900)
        event = self.programme(channel, "event", 300, 540, 10)
        emergency = self.programme(channel, "emergency", 360, 420, 20)
        fallback = self.programme(channel, "fallback", 0, 600)
        return Playlist(
            channel,
            1,
            "grant-r1",
            NOW,
            NOW + timedelta(minutes=25),
            (base, event, emergency),
            fallback,
        )

    def manifest(self, playlist):
        return ReleaseManifestV2(
            playlist.revision,
            playlist.channel,
            "a" * 64,
            playlist.digest,
            playlist.grant_revision,
            "fixture-signer",
            playlist.expires_at,
            "fixture-host-group",
            1,
            playlist.issued_at,
        )

    def stage(self, playlist, *, expected=0, manifest=None, verifier=None, now=NOW):
        signed = manifest or self.manifest(playlist)
        return self.book.stage(
            playlist,
            signed,
            b"fixture-verification",
            expected_revision=expected,
            now=now,
            rights=self.rights,
            verifier=verifier or SyntheticVerifier(signed),
            approval_allowed=lambda *_: True,
        )

    def revoke(self, channel, name, instant):
        event = ConsentEvent(
            self.holders[channel, name],
            len(self.policy.consent) + 1,
            ConsentAction.WITHDRAW,
            instant,
            "fixture-owner",
            (REF,),
        )
        self.policy = replace(
            self.policy,
            generation=self.policy.generation + 1,
            consent=(*self.policy.consent, event),
        )


class PlaylistTests(PlaylistFixture):
    def test_dst_fold_and_nonexistent_wall_time(self):
        repeated = datetime(2026, 11, 1, 1, 30)
        with self.assertRaises(ContractError):
            wall_time(repeated, "America/New_York")
        choice = wall_time(repeated, "America/New_York", fold=1)
        self.assertEqual(choice, datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc))
        with self.assertRaises(ContractError):
            wall_time(datetime(2026, 3, 8, 2, 30), "America/New_York")

    def test_override_precedence_gaps_and_midnight(self):
        playlist = self.playlists["ch1"]
        windows = playlist.windows()
        self.assertEqual(
            [window.programme.id if window.programme else None for window in windows],
            ["base", "event", "emergency", "event", "base", None],
        )
        self.assertEqual(windows[2].starts_at, NOW + timedelta(minutes=6))
        self.assertEqual(windows[5].starts_at.date().isoformat(), "2027-01-01")
        self.assertIsNone(windows[5].slot("ch1", playlist.digest))
        self.assertEqual(
            playlist.digest,
            replace(playlist, programmes=tuple(reversed(playlist.programmes))).digest,
        )
        self.assertEqual(playlist, Playlist.parse(playlist.to_wire()))

    def test_equal_priority_overlap_and_cross_channel_assets_are_rejected(self):
        playlist, foreign = self.playlists["ch1"], self.playlists["ch2"]
        base, event, emergency = playlist.programmes
        with self.assertRaisesRegex(ContractError, "overlapping"):
            replace(playlist, programmes=(base, event, replace(emergency, priority=event.priority)))
        with self.assertRaisesRegex(ContractError, "scope"):
            replace(
                playlist,
                programmes=(replace(base, asset=foreign.programmes[0].asset), event, emergency),
            )

    def test_atomic_revision_retains_last_valid_on_failed_signature_revocation_and_race(self):
        playlist = self.playlists["ch1"]
        accepted = self.stage(playlist)
        self.assertEqual(self.book.head("ch1"), accepted)
        self.assertIsNone(self.book.head("ch2"))
        newer = replace(playlist, revision=2)
        with self.assertRaises(PermissionError):
            self.stage(newer, expected=1, verifier=SyntheticVerifier(self.manifest(playlist)))
        with self.assertRaises(ContractError):
            self.stage(newer, expected=0)
        self.revoke("ch1", "event", NOW)
        with self.assertRaises(PermissionError):
            self.stage(newer, expected=1)
        self.assertEqual(self.book.head("ch1"), accepted)
        self.assertEqual(self.stage(self.playlists["ch2"]).playlist.channel, "ch2")

    def test_atomic_retry_requires_identical_current_release_and_rechecks_rights(self):
        playlist = self.playlists["ch1"]
        accepted = self.stage(playlist)
        self.assertEqual(self.stage(playlist), accepted)
        foreign_manifest = replace(self.manifest(playlist), image_digest="b" * 64)
        with self.assertRaisesRegex(ContractError, "compare-and-swap"):
            self.stage(playlist, manifest=foreign_manifest)
        self.revoke("ch1", "event", NOW)
        with self.assertRaises(PermissionError):
            self.stage(playlist)
        self.assertEqual(self.book.head("ch1"), accepted)
        self.assertIsNone(self.book.head("ch2"))
