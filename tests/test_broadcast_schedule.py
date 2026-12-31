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

    def test_signed_rollback_keeps_the_immutable_artifact_and_rechecks_restored_programme(self):
        initial = self.playlists["ch1"]
        self.stage(initial)
        second = replace(initial, revision=2, programmes=(initial.programmes[0],))
        self.stage(second, expected=1)
        third = replace(initial, revision=3)
        manifest = replace(self.manifest(third), playlist_digest=initial.digest,
                           rollback_from_revision=2, restore_revision=1)
        changed = replace(third, programmes=(initial.programmes[0],))
        with self.assertRaisesRegex(ContractError, "remaining historical programme"):
            self.stage(changed, expected=2, manifest=manifest)
        with self.assertRaisesRegex(ContractError, "historical playlist artifact"):
            self.stage(third, expected=2, manifest=replace(manifest, playlist_digest=third.digest))
        accepted = self.stage(third, expected=2, manifest=manifest)
        self.assertEqual(accepted.artifact_sha256, initial.digest)
        self.assertNotEqual(accepted.playlist.digest, initial.digest)
        self.assertEqual(accepted.playlist.revision, 3)
        self.assertEqual(self.book.head("ch1"), accepted)
        self.revoke("ch1", "event", NOW)
        with self.assertRaises(PermissionError):
            self.stage(third, expected=2, manifest=manifest)

    def test_release_gate_and_playlist_book_agree_on_the_rollback_artifact(self):
        from hashlib import sha256

        from vjstv.broadcast_release import InstallationEvidence, PlaybackEvidence, ReleaseGate, ReleaseRules
        from vjstv.broadcast_security import (
            Action, AuthenticatedPeer, CredentialInventory, CredentialKind, CredentialMetadata,
            CredentialState, MachinePolicy, MachineScope, Zone,
        )

        first = self.playlists["ch1"]
        second = replace(first, revision=2, programmes=(first.programmes[0],))
        third = replace(first, revision=3)
        releases = (self.manifest(first), self.manifest(second),
                    replace(self.manifest(third), playlist_digest=first.digest,
                            rollback_from_revision=2, restore_revision=1))

        class FixtureVerification:
            def verify(self, message, signature, signer_id):
                return signer_id == "fixture-signer" and signature == sha256(message).digest()

        verifier = FixtureVerification()
        gate = ReleaseGate(":memory:", channel="ch1", host_group="fixture-host-group", verifier=verifier)
        self.addCleanup(gate.close)
        roles = {
            "fixture-signer": (Zone.RELEASE_APPROVAL, ()),
            "fixture-host": (Zone.HOST_SUPERVISOR, (Action.STAGE_RELEASE, Action.AUTHORIZE_ACTIVATION)),
            "fixture-owner": (Zone.OWNER_CONSOLE, (Action.STAGE_ROLLBACK,)),
            "fixture-install": (Zone.INSTALLATION_OBSERVER, (Action.ATTEST_INSTALLATION,)),
            "fixture-view": (Zone.PLAYBACK_OBSERVER, (Action.ATTEST_PLAYBACK,)),
        }
        machines = MachinePolicy(CredentialInventory(
            CredentialMetadata(name, name, "fixture-owner", zone,
                               CredentialKind.MACHINE if actions else CredentialKind.RELEASE_SIGNING,
                               CredentialState.ACTIVE, NOW - timedelta(seconds=1), NOW + timedelta(hours=1))
            for name, (zone, actions) in roles.items()
        ), [MachineScope(name, action, "ch1") for name, (_, actions) in roles.items() for action in actions])
        rules = ReleaseRules("ch1", "fixture-host-group", 1, "fixture-signer", "grant-r1",
                             frozenset((row.image_digest, row.playlist_digest) for row in releases),
                             NOW + timedelta(hours=1))

        def at(seconds):
            return NOW + timedelta(seconds=seconds)

        def peer(name):
            return AuthenticatedPeer(name, name, Zone.RELEASE_GATE, at(-1), at(60))

        for index, (playlist, release) in enumerate(zip((first, second, third), releases, strict=True)):
            begin = 5 * index
            seconds = at(begin)
            signature = sha256(release.bytes_to_sign()).digest()
            digest = signature.hex()
            stager = peer("fixture-owner" if index == 2 else "fixture-host")
            self.assertTrue(gate.stage(release, signature, peer=stager, machines=machines,
                                       rules=rules, now=seconds).allowed)
            accepted = self.book.stage(playlist, release, signature, expected_revision=index, now=seconds,
                                       rights=self.rights, verifier=verifier, approval_allowed=lambda *_: True)
            self.assertEqual(accepted.artifact_sha256, release.playlist_digest)
            self.assertTrue(gate.authorize_activation(playlist.revision, digest, peer=peer("fixture-host"),
                                                       machines=machines, rules=rules, now=seconds).allowed)
            install = InstallationEvidence(f"fixture-install-{index}", playlist.revision, digest,
                                           release.image_digest, accepted.artifact_sha256, at(begin + 1))
            playback = PlaybackEvidence(f"fixture-view-{index}", playlist.revision, digest,
                                        at(begin + 2), at(begin + 3), 5, 5 if index == 1 else 8)
            decision = gate.verify_deployment(install, playback, installer=peer("fixture-install"),
                                              observer=peer("fixture-view"), machines=machines, rules=rules,
                                              now=at(begin + 3))
            self.assertEqual(decision.allowed, index != 1)
        self.assertEqual(gate.last_verified_revision(), 3)
        self.assertEqual(self.book.head("ch1").playlist.revision, 3)
