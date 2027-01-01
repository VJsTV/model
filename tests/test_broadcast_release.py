from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from vjstv.broadcast_release import InstallationEvidence, PlaybackEvidence, ReleaseCheckpoint, ReleaseGate, ReleaseRules
from vjstv.broadcast_security import (
    Action, AuthenticatedPeer, CredentialInventory, CredentialKind, CredentialMetadata,
    CredentialState, MachinePolicy, MachineScope, Zone,
)
from vjstv.contracts import ContractError
from vjstv.release_policy import ReleaseManifest, ReleaseManifestV2, authorize_release
from vjstv.release_verifier import OpenSSLEd25519Verifier

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
LATER = NOW + timedelta(seconds=10)
FIXTURES = Path(__file__).parent / "fixtures"
A = ("a" * 64, "b" * 64)
B = ("c" * 64, "d" * 64)


class SyntheticVerifier:
    """Deterministic policy-test double. Real Ed25519 has a separate fixture."""

    def verify(self, message, signature, signer_id):
        return signer_id == "signer-a" and signature == sha256(message).digest()


def candidate(revision=1, **changes):
    return replace(ReleaseManifestV2(revision, "ch1", *A, "grant1", "signer-a",
                                     NOW + timedelta(minutes=30), "fixture-group", 1,
                                     NOW - timedelta(minutes=1)), **changes)


def credential(credential_id, zone, kind=CredentialKind.MACHINE):
    return CredentialMetadata(credential_id, credential_id, "fixture-owner", zone, kind,
                              CredentialState.ACTIVE, NOW - timedelta(days=1), NOW + timedelta(days=1))


def peer(key, audience=Zone.RELEASE_GATE, principal=None):
    return AuthenticatedPeer(key, principal or key, audience,
                             NOW - timedelta(seconds=30), NOW + timedelta(minutes=3))


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.credentials = [
            credential("signer-a", Zone.RELEASE_APPROVAL, CredentialKind.RELEASE_SIGNING),
            credential("host-a", Zone.HOST_SUPERVISOR), credential("owner-a", Zone.OWNER_CONSOLE),
            credential("install-a", Zone.INSTALLATION_OBSERVER), credential("play-a", Zone.PLAYBACK_OBSERVER),
            credential("scheduler-a", Zone.SCHEDULER),
        ]
        self.scopes = [MachineScope(key, action, "ch1") for key, action in (
            ("host-a", Action.STAGE_RELEASE), ("host-a", Action.AUTHORIZE_ACTIVATION),
            ("owner-a", Action.STAGE_ROLLBACK),
            ("install-a", Action.ATTEST_INSTALLATION), ("play-a", Action.ATTEST_PLAYBACK),
            ("scheduler-a", Action.REQUEST_CHANNEL_APPLY),
        )]
        self.machines = self.policy()
        self.rules = ReleaseRules("ch1", "fixture-group", 1, "signer-a", "grant1", frozenset({A, B}),
                                  NOW + timedelta(hours=1))
        self.gate = self.make_gate()
        self.addCleanup(self.gate.close)

    def policy(self, *, revoked=(), shared_playback_identity=False):
        records = [replace(item, state=CredentialState.REVOKED) if item.credential_id in revoked
                   else replace(item, principal="install-a") if shared_playback_identity and item.credential_id == "play-a"
                   else item for item in self.credentials]
        return MachinePolicy(CredentialInventory(records), self.scopes)

    def make_gate(self, path=":memory:", *, verifier=SyntheticVerifier()):
        return ReleaseGate(path, channel="ch1", host_group="fixture-group", verifier=verifier)

    def stage(self, release, gate=None, **changes):
        options = dict(signature=sha256(release.bytes_to_sign()).digest(), peer=peer("host-a"),
                       machines=self.machines, rules=self.rules, now=NOW)
        options.update(changes)
        return (gate or self.gate).stage(release, **options)

    def activate(self, release, gate=None, **changes):
        options = dict(peer=peer("host-a"), machines=self.machines, rules=self.rules, now=NOW)
        options.update(changes)
        digest = sha256(release.bytes_to_sign()).hexdigest()
        return (gate or self.gate).authorize_activation(release.revision, digest, **options)

    def observations(self, release):
        digest = sha256(release.bytes_to_sign()).hexdigest()
        install = InstallationEvidence(f"install:{release.revision}", release.revision, digest,
                                       release.image_digest, release.playlist_digest, NOW + timedelta(seconds=1))
        playback = PlaybackEvidence(f"play:{release.revision}", release.revision, digest,
                                   NOW + timedelta(seconds=2), NOW + timedelta(seconds=5), 10, 20)
        return install, playback

    def verify(self, release, *, installation=None, playback=None, **changes):
        default_install, default_play = self.observations(release)
        options = dict(installer=peer("install-a"), observer=peer("play-a"), machines=self.machines,
                       rules=self.rules, now=LATER)
        options.update(changes)
        return self.gate.verify_deployment(installation or default_install, playback or default_play, **options)

    def publish(self, release):
        self.assertTrue(self.stage(release).allowed)
        self.assertTrue(self.activate(release).allowed)
        self.assertTrue(self.verify(release).allowed)

    def test_synthetic_rejection_matrix_leaves_no_state(self):
        scenarios = json.loads((FIXTURES / "broadcast_release_rejections_v1.json").read_text())["scenarios"]
        inputs = {
            "invalid_signature": (candidate(), {"signature": b"wrong fixture bytes"}),
            "missing_verifier": (candidate(), {"gate": self.make_gate(verifier=None)}),
            "revoked_credential": (candidate(), {"machines": self.policy(revoked={"signer-a"})}),
            "unapproved_artifacts": (candidate(playlist_digest=B[1]), {}),
            "old_epoch": (candidate(), {"rules": replace(self.rules, epoch=2)}),
            "expired_manifest": (candidate(expires_at=NOW), {}),
            "cross_host_manifest": (candidate(host_group="foreign-group"), {}),
            "withdrawn_rights": (candidate(), {"rules": replace(self.rules, grant_revision="new-grant")}),
            "unauthorized_host_operation": (candidate(), {"peer": peer("scheduler-a")}),
        }
        self.addCleanup(inputs["missing_verifier"][1]["gate"].close)
        self.assertEqual(inputs.keys(), scenarios.keys())
        for name, code in scenarios.items():
            with self.subTest(scenario=name):
                release, options = inputs[name]
                result = self.stage(release, **options)
                self.assertFalse(result.allowed)
                self.assertEqual(result.code, code)
                self.assertIsNone(self.gate.evidence_record(1))

    def test_stage_requires_one_activation_and_independent_observations(self):
        release = candidate()
        self.assertTrue(self.stage(release).allowed)
        self.assertIsNone(self.gate.last_verified_revision())
        self.assertEqual(self.verify(release).code, "evidence_binding_mismatch")
        stage_only = MachinePolicy(self.machines.inventory, [MachineScope("host-a", Action.STAGE_RELEASE, "ch1")])
        self.assertEqual(self.activate(release, machines=stage_only).code, "activation_not_authorized")
        self.assertTrue(self.activate(release).allowed)
        self.assertEqual(self.activate(release).code, "no_matching_staged_release")
        self.assertIsNone(self.gate.last_verified_revision())
        self.assertEqual(self.gate.verify_deployment(
            None, None, installer=peer("install-a"), observer=peer("play-a"),
            machines=self.machines, rules=self.rules, now=LATER,
        ).code, "independent_evidence_missing")
        self.assertEqual(self.verify(release, observer=peer("install-a")).code, "independent_observers_required")
        self.assertEqual(self.verify(release, observer=peer("play-a", principal="install-a"),
                                     machines=self.policy(shared_playback_identity=True)).code,
                         "independent_observers_required")
        self.assertEqual(self.verify(release, now=NOW + timedelta(minutes=3)).code, "independent_observers_required")
        self.assertTrue(self.verify(release).allowed)
        receipt = self.gate.evidence_record(1)
        self.assertEqual(receipt["state"], "verified")
        self.assertEqual(receipt["observed_image_digest"], A[0])
        self.assertEqual(receipt["frames_after"], 20)
        self.assertNotIn("signature", receipt)
        self.assertEqual(self.gate.last_verified_revision(), 1)

    def test_signed_epoch_advance_does_not_reset_revision_and_old_policy_cannot_stage(self):
        first = candidate(3)
        self.assertTrue(self.stage(first).allowed)
        advance = replace(self.rules, epoch=2)
        self.assertEqual(self.stage(candidate(1, epoch=2), rules=advance).code, "release_replay")
        self.assertTrue(self.stage(candidate(4, epoch=2), rules=advance).allowed)
        self.assertEqual(self.gate.evidence_record(3)["failure"], "approval_invalidated_or_expired")
        self.assertEqual(self.stage(candidate(5)).code, "release_replay")

    def test_revocation_after_staging_blocks_activation_and_verification(self):
        release = candidate()
        self.assertTrue(self.stage(release).allowed)
        self.assertEqual(self.activate(release, machines=self.policy(revoked={"signer-a"})).code,
                         "signer_unavailable")
        self.assertTrue(self.activate(release).allowed)
        self.assertEqual(self.verify(release, rules=replace(self.rules, grant_revision="new-grant")).code,
                         "rights_grant_not_current")
        self.assertEqual(self.verify(release, machines=self.policy(revoked={"play-a"})).code,
                         "independent_observers_required")
        self.assertIsNone(self.gate.last_verified_revision())

    def test_rollback_requires_owner_and_currently_eligible_last_known_good(self):
        self.publish(candidate())
        failed = candidate(2, image_digest=B[0], playlist_digest=B[1])
        self.assertTrue(self.stage(failed).allowed)
        self.assertTrue(self.activate(failed).allowed)
        install, observation = self.observations(failed)
        self.assertEqual(self.verify(failed, installation=replace(install, manifest_digest="e" * 64)).code,
                         "evidence_binding_mismatch")
        frozen = replace(observation, frames_after=observation.frames_before)
        self.assertEqual(self.verify(failed, playback=frozen).code, "playback_not_progressing")
        self.assertEqual(self.gate.last_verified_revision(), 1)
        rollback = candidate(3, rollback_from_revision=2, restore_revision=1)
        self.assertEqual(self.stage(rollback).code, "stage_not_authorized")
        self.assertEqual(self.stage(rollback, peer=peer("owner-a"),
                                    rules=replace(self.rules, approved_artifacts=frozenset({B}))).code,
                         "artifacts_unapproved")
        self.assertTrue(self.stage(rollback, peer=peer("owner-a")).allowed)
        self.assertTrue(self.activate(rollback).allowed)
        self.assertTrue(self.verify(rollback).allowed)
        receipt = self.gate.evidence_record(3)
        self.assertEqual((receipt["rollback_from_revision"], receipt["restore_revision"]), (2, 1))
        self.assertEqual(self.gate.last_verified_revision(), 3)
        self.assertEqual(self.stage(candidate(2)).code, "release_replay")

    def test_roll_back_an_invalidated_historically_verified_release(self):
        self.publish(candidate())
        current = candidate(2, image_digest=B[0], playlist_digest=B[1])
        self.assertTrue(self.stage(current).allowed)
        self.assertTrue(self.activate(current).allowed)
        self.assertTrue(self.verify(current).allowed)
        rollback = candidate(3, rollback_from_revision=2, restore_revision=1)
        self.assertEqual(self.stage(rollback, peer=peer("owner-a")).code,
                         "rollback_requires_failed_or_invalidated_release")
        policy = replace(self.rules, approved_artifacts=frozenset({A}))
        self.assertTrue(self.stage(rollback, peer=peer("owner-a"), rules=policy).allowed)
        self.assertEqual(self.gate.evidence_record(2)["state"], "verified")
        self.assertTrue(self.activate(rollback, rules=policy).allowed)
        self.assertTrue(self.verify(rollback, rules=policy).allowed)

    def test_evidence_ids_cannot_be_replayed_across_observer_roles(self):
        self.publish(candidate())
        release = candidate(2)
        self.assertTrue(self.stage(release).allowed)
        self.assertTrue(self.activate(release).allowed)
        install, playback = self.observations(release)
        self.assertEqual(self.verify(release, installation=replace(install, evidence_id="play:1")).code,
                         "evidence_replay")
        stale = replace(playback, started_at=NOW - timedelta(seconds=2))
        self.assertEqual(self.verify(release, playback=stale).code, "evidence_not_current")
        self.assertEqual(self.gate.last_verified_revision(), 1)
        self.assertTrue(self.verify(release).allowed)

    def test_installed_artifacts_must_match_the_manifest(self):
        release = candidate()
        self.assertTrue(self.stage(release).allowed)
        self.assertTrue(self.activate(release).allowed)
        install, _ = self.observations(release)
        decision = self.verify(release, installation=replace(install, image_digest=B[0]))
        self.assertEqual(decision.code, "installed_artifact_mismatch")
        self.assertIsNone(self.gate.last_verified_revision())
        self.assertEqual(self.gate.evidence_record(1)["observed_image_digest"], B[0])

    def test_persistent_replay_atomic_staging_and_restore_checkpoint(self):
        with TemporaryDirectory() as path:
            path = Path(path) / "release.sqlite3"
            start = Barrier(2)

            def attempt():
                gate = self.make_gate(path)
                try:
                    start.wait(timeout=5)
                    return self.stage(candidate(), gate=gate).code
                finally:
                    gate.close()

            # Create the empty ledger before exercising parallel writers.
            self.make_gate(path).close()
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = tuple(pool.map(lambda _: attempt(), range(2)))
            self.assertCountEqual(outcomes, ("staged", "release_replay"))
            reopened = self.make_gate(path)
            try:
                self.assertEqual(self.stage(candidate(), gate=reopened).code, "release_replay")
                checkpoint = ReleaseCheckpoint(2, "f" * 64, "verified")
                self.assertEqual(self.stage(candidate(3), gate=reopened,
                                            rules=replace(self.rules, checkpoint=checkpoint)).code,
                                 "ledger_behind_checkpoint")
            finally:
                reopened.close()
            with self.assertRaises(ContractError):
                ReleaseGate(path, channel="ch2", host_group="fixture-group", verifier=SyntheticVerifier())

    def test_backup_at_same_revision_cannot_reauthorize_a_consumed_activation(self):
        release = candidate()
        with TemporaryDirectory() as directory:
            primary = Path(directory) / "primary.sqlite3"
            backup = Path(directory) / "backup.sqlite3"
            gate = self.make_gate(primary)
            try:
                self.assertTrue(self.stage(release, gate=gate).allowed)
                shutil.copyfile(primary, backup)
                self.assertTrue(self.activate(release, gate=gate).allowed)
                checkpoint = gate.checkpoint()
                self.assertEqual(checkpoint.state, "activation_authorized")
            finally:
                gate.close()
            restored = self.make_gate(backup)
            try:
                current = replace(self.rules, checkpoint=checkpoint)
                self.assertEqual(self.activate(release, gate=restored, rules=current).code,
                                 "ledger_behind_checkpoint")
                wrong = replace(checkpoint, manifest_digest="f" * 64)
                self.assertEqual(self.activate(release, gate=restored, rules=replace(current, checkpoint=wrong)).code,
                                 "ledger_checkpoint_mismatch")
            finally:
                restored.close()


    def test_incomplete_ledger_snapshot_requires_owner_review(self):
        release = candidate()
        self.assertTrue(self.stage(release).allowed)
        checkpoint = self.gate.checkpoint()
        # Emulate an incomplete local backup without constructing another release.
        with self.gate._db:
            self.gate._db.execute("UPDATE broadcast_release SET manifest=? WHERE revision=1",
                                  (b"incomplete stored data",))
        rules = replace(self.rules, checkpoint=checkpoint)
        self.assertEqual(self.activate(release, rules=rules).code, "release_ledger_inconsistent")
        self.assertIsNone(self.gate.evidence_record(release.revision))
        with self.assertRaises(ContractError):
            self.gate.checkpoint()

    def test_current_verification_requires_current_signer_and_fresh_playback(self):
        release = candidate()
        self.publish(release)
        digest = sha256(release.bytes_to_sign()).hexdigest()
        settings = {"machines": self.machines, "rules": self.rules, "now": LATER,
                    "observations_current": lambda revision, digest, install, play, now:
                    (revision, install, play) == (1, "install:1", "play:1")}
        self.assertTrue(self.gate.current_verification(1, digest, **settings).allowed)
        revoked = settings | {"machines": self.policy(revoked={"signer-a"})}
        self.assertEqual(self.gate.current_verification(1, digest, **revoked).code, "signer_unavailable")
        stale = settings | {"now": NOW + timedelta(minutes=5)}
        self.assertEqual(self.gate.current_verification(1, digest, **stale).code, "playback_evidence_stale")
        unavailable = settings | {"observations_current": lambda *_: False}
        self.assertEqual(self.gate.current_verification(1, digest, **unavailable).code,
                         "independent_evidence_not_current")
        self.assertEqual(self.gate.last_verified_revision(), 1)


class ManifestAndVerifierTests(unittest.TestCase):
    def test_v1_signature_encoding_is_unchanged_and_delegation_fails_closed(self):
        release = ReleaseManifest(1, "ch1", *A, "grant1", "signer-a", NOW + timedelta(minutes=30))
        expected = json.dumps({"revision": 1, "channel": "ch1", "image_digest": A[0], "playlist_digest": A[1],
                               "grant_revision": "grant1", "signer_id": "signer-a",
                               "expires_at": "2026-12-30T12:30:00+00:00"}, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(release.bytes_to_sign(), expected)

        class UnavailableVerifier:
            def verify(self, *_):
                raise RuntimeError("synthetic verifier outage")

        decision = authorize_release(release, b"fixture", UnavailableVerifier(), "signer-a", 0, "ch1", "grant1", NOW)
        self.assertFalse(decision.allowed)

    def test_v2_requires_canonical_versioned_encoding(self):
        payload = candidate().bytes_to_sign()
        self.assertEqual(ReleaseManifestV2.parse(payload), candidate())
        for variant in (payload + b"\n", payload.replace(b'"epoch":1', b'"epoch":1,"epoch":1'),
                        payload.replace(b'"schema_version":"2"', b'"schema_version":"1"'),
                        payload.replace(b'"restore_revision":null,', b'')):
            with self.subTest(variant=variant[:50]), self.assertRaises(ContractError):
                ReleaseManifestV2.parse(variant)
        with self.assertRaises(ContractError):
            candidate(expires_at=NOW + timedelta(hours=2))

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL 3 CLI is required for the Ed25519 fixture")
    def test_real_openssl_ed25519_verifier_in_release_gate(self):
        executable = shutil.which("openssl")
        version = subprocess.run([executable, "version"], capture_output=True, check=True, timeout=3).stdout
        if not version.startswith(b"OpenSSL 3."):
            self.skipTest("OpenSSL 3 CLI is required for the Ed25519 fixture")
        fixture = json.loads((FIXTURES / "signed_broadcast_release_v2.json").read_text())
        payload = fixture["payload"].encode()
        signature = bytes.fromhex(fixture["signature_hex"])
        verifier = OpenSSLEd25519Verifier(executable, {
            fixture["signer_id"]: bytes.fromhex(fixture["public_key_hex"]),
        })
        release = ReleaseManifestV2.parse(payload)
        self.assertEqual(release, candidate())
        self.assertTrue(verifier.verify(payload, signature, "signer-a"))
        self.assertFalse(verifier.verify(payload, signature, "different-signer"))
        self.assertFalse(verifier.verify(candidate(2).bytes_to_sign(), signature, "signer-a"))
        self.assertFalse(verifier.verify(payload, b"\0" * 64, "signer-a"))
        inventory = CredentialInventory([credential("signer-a", Zone.RELEASE_APPROVAL, CredentialKind.RELEASE_SIGNING),
                                         credential("host-a", Zone.HOST_SUPERVISOR)])
        machines = MachinePolicy(inventory, [MachineScope("host-a", Action.STAGE_RELEASE, "ch1")])
        rules = ReleaseRules("ch1", "fixture-group", 1, "signer-a", "grant1", frozenset({A}),
                             NOW + timedelta(hours=1))
        gate = ReleaseGate(":memory:", channel="ch1", host_group="fixture-group", verifier=verifier)
        self.addCleanup(gate.close)
        self.assertTrue(gate.stage(release, signature, peer=peer("host-a"), machines=machines, rules=rules, now=NOW).allowed)
