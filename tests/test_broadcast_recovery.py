from dataclasses import replace
from datetime import timedelta

from test_broadcast_schedule import NOW, PlaylistFixture
from vjstv.broadcast import AckStatus, ApplyReceipt, Observation, PlaybackReport
from vjstv.broadcast_recovery import RecoveryController, RecoveryPolicy
from vjstv.broadcast_schedule import PlaylistBook
from vjstv.broadcast_security import (
    Action,
    AuthenticatedPeer,
    CredentialInventory,
    CredentialKind,
    CredentialMetadata,
    CredentialState,
    MachinePolicy,
    MachineScope,
    Zone,
)
from vjstv.contracts import ContractError


class RecoveryTests(PlaylistFixture):
    def setUp(self):
        super().setUp()
        for playlist in self.playlists.values():
            self.stage(playlist)
        self.credentials = {
            "host": self.credential("host", Zone.INSTALLATION_OBSERVER),
            "probe": self.credential("probe", Zone.PLAYBACK_OBSERVER),
        }
        self.scopes = tuple(
            MachineScope(credential, action, channel)
            for credential, action in (
                ("host", Action.ATTEST_INSTALLATION),
                ("probe", Action.ATTEST_PLAYBACK),
            )
            for channel in self.channels
        )

    @staticmethod
    def credential(name, zone):
        return CredentialMetadata(
            name,
            name,
            "fixture-owner",
            zone,
            CredentialKind.MACHINE,
            CredentialState.ACTIVE,
            NOW - timedelta(seconds=1),
            NOW + timedelta(hours=1),
        )

    @staticmethod
    def peer(name, instant=NOW):
        return AuthenticatedPeer(
            name, name, Zone.RELEASE_GATE, instant, instant + timedelta(minutes=1)
        )

    def control(self, *, book=None, policy=RecoveryPolicy()):
        book = book or self.book

        def permitted(peer, action, name, now):
            return MachinePolicy(
                CredentialInventory(self.credentials.values()), self.scopes
            ).permits(peer, action, name, now)

        return RecoveryController(
            book,
            self.rights,
            release_allowed=lambda *_: True,
            machine_allowed=permitted,
            policy=policy,
        )

    def ack(self, control, operation, instant, *, applied=True):
        return control.acknowledge(
            ApplyReceipt(operation, "host", applied, instant), self.peer("host", instant), instant
        )

    def observe(self, control, operation, instant, *, before=0, after=1, playable=True):
        report = PlaybackReport(
            operation, "probe", instant, instant + timedelta(seconds=1), before, after, playable
        )
        return control.observe(report, self.peer("probe", instant), report.observed_at)

    def test_three_channels_frozen_primary_can_fail_over_independently(self):
        from evals.broadcast.recovery_rehearsal import run

        ctl = self.control(policy=RecoveryPolicy(primary_attempts=1))
        report = run(ctl, NOW, self.peer)
        fallback = next(row for row in report["timeline"] if row["decision"] == "PROPOSE_FAILOVER")
        self.assertEqual(fallback["asset"], "ch2-fallback")
        self.assertEqual(
            fallback["observations"], {"ch1": "LIVE", "ch2": "STARTING", "ch3": "LIVE"}
        )
        self.assertEqual(
            {row["code"] for row in report["incidents"]},
            {"PLAYBACK_FROZEN", "PRIMARY_BUDGET_EXHAUSTED"},
        )

    def test_old_ack_is_fenced_across_new_playlist_and_live_override(self):
        ctl = self.control()
        old = ctl.tick("ch1", NOW).operation
        self.stage(replace(self.playlists["ch1"], revision=2), expected=1)
        after = NOW + timedelta(seconds=1)
        self.assertEqual(self.ack(ctl, old, after), AckStatus.STALE)
        self.assertEqual(ctl.tick("ch1", after).decision, "WAIT_FOR_LEASE_EXPIRY")
        event = NOW + timedelta(minutes=5)
        upcoming = ctl.tick("ch1", event)
        self.assertEqual(upcoming.operation.asset_id, "ch1-event")
        self.assertIsNone(upcoming.view.applied_revision)
        self.assertEqual(upcoming.view.desired_revision, 2)
        self.assertEqual(self.ack(ctl, old, event), AckStatus.STALE)
        self.assertEqual(ctl.tick("ch1", event).decision, "IN_FLIGHT")
        self.assertEqual(ctl.incidents("ch1")[0].revision, 1)
        self.assertEqual(ctl.status("ch2", event).desired_revision, 1)

    def test_restart_preserves_lease_and_budget_but_requires_fresh_observation(self):
        ctl = self.control()
        old = ctl.tick("ch1", NOW).operation
        ch2 = ctl.tick("ch2", NOW).operation
        self.assertEqual(self.ack(ctl, ch2, NOW), AckStatus.APPLIED)
        self.assertTrue(self.observe(ctl, ch2, NOW))
        restarted = self.control()
        with self.assertRaises(PermissionError):
            ctl.tick("ch1", NOW + timedelta(seconds=1))
        self.assertEqual(restarted.status("ch2", NOW + timedelta(seconds=1)).applied_revision, 1)
        self.assertEqual(restarted.status("ch2", NOW + timedelta(seconds=1)).observed_revision, 1)
        self.assertEqual(
            restarted.status("ch2", NOW + timedelta(seconds=1)).observation, Observation.UNKNOWN
        )
        self.assertEqual(self.ack(restarted, old, NOW + timedelta(seconds=2)), AckStatus.STALE)
        self.assertEqual(
            restarted.tick("ch1", NOW + timedelta(seconds=9)).decision, "WAIT_FOR_LEASE_EXPIRY"
        )
        self.assertEqual(restarted.tick("ch1", NOW + timedelta(seconds=10)).decision, "BACKOFF")
        new = restarted.tick("ch1", NOW + timedelta(seconds=13)).operation
        self.assertIsNotNone(new)
        self.assertNotEqual(old.operation_id, new.operation_id)
        self.assertEqual(len(restarted.incidents("ch1")), 1)

    def test_backup_reopen_retains_revision_floor_and_rechecks_matched_receipts(self):
        control = self.control()
        original = control.tick("ch1", NOW).operation
        self.assertEqual(self.ack(control, original, NOW), AckStatus.APPLIED)
        self.assertTrue(self.observe(control, original, NOW))
        second = replace(self.playlists["ch1"], revision=2)
        self.stage(second, expected=1)
        reopen = PlaylistBook(self.channels)
        self.addCleanup(reopen.close)
        self.book.db.backup(reopen.db)
        restarted = self.control(book=reopen)
        later = NOW + timedelta(seconds=2)
        self.assertEqual(restarted.status("ch1", later).observation, Observation.UNKNOWN)
        rollback = replace(self.playlists["ch1"], revision=3)
        manifest = replace(self.manifest(rollback), playlist_digest=self.playlists["ch1"].digest,
                           rollback_from_revision=2, restore_revision=1)
        from test_broadcast_schedule import SyntheticVerifier

        reopen.stage(
            rollback,
            manifest,
            b"fixture-verification",
            expected_revision=2,
            now=later,
            rights=self.rights,
            verifier=SyntheticVerifier(manifest),
            approval_allowed=lambda *_: True,
        )
        new = restarted.tick("ch1", later)
        self.assertEqual(new.view.desired_revision, 3)
        self.assertNotEqual(new.operation.operation_id, original.operation_id)
        self.assertFalse(self.observe(restarted, original, later))

    def test_withdrawal_denies_pending_ack_and_expired_fallback_stops(self):
        ctl = self.control()
        original = ctl.tick("ch1", NOW).operation
        after = NOW + timedelta(seconds=1)
        self.revoke("ch1", "base", after)
        self.assertEqual(self.ack(ctl, original, after), AckStatus.STALE)
        self.assertEqual(ctl.tick("ch1", after).decision, "WAIT_FOR_LEASE_EXPIRY")
        failover = ctl.tick("ch1", NOW + timedelta(seconds=11))
        self.assertEqual(failover.operation.asset_id, "ch1-fallback")
        self.revoke("ch2", "base", NOW + timedelta(seconds=650))
        late = ctl.tick("ch2", NOW + timedelta(seconds=651))
        self.assertEqual(late.decision, "STOP_PROPOSED")
        self.assertIsNone(late.operation)
        self.assertEqual(late.view.observation, Observation.UNKNOWN)

    def test_bounded_budgets_escalate_after_failed_fallback(self):
        ctl = self.control(policy=RecoveryPolicy(primary_attempts=1, fallback_attempts=1))
        first = ctl.tick("ch1", NOW).operation
        self.assertEqual(
            ctl.acknowledge(ApplyReceipt(first, "host", False, NOW), self.peer("host"), NOW),
            AckStatus.FAILED,
        )
        second = ctl.tick("ch1", NOW + timedelta(seconds=1)).operation
        self.assertEqual(second.asset_id, "ch1-fallback")
        later = NOW + timedelta(seconds=2)
        receipt = ApplyReceipt(second, "host", False, later)
        self.assertEqual(ctl.acknowledge(receipt, self.peer("host"), later), AckStatus.FAILED)
        self.assertEqual(ctl.acknowledge(receipt, self.peer("host"), later), AckStatus.DUPLICATE)
        for instant in (later, later + timedelta(seconds=10)):
            self.assertEqual(ctl.tick("ch1", instant).decision, "OPERATOR_REVIEW")
        self.assertEqual(
            sum(row.code == "FALLBACK_BUDGET_EXHAUSTED" for row in ctl.incidents("ch1")), 1
        )

    def test_future_replayed_and_revoked_probe_cannot_set_live(self):
        ctl = self.control()
        op = ctl.tick("ch1", NOW).operation
        wrong = ApplyReceipt(op, "host", True, NOW)
        self.assertEqual(ctl.acknowledge(wrong, self.peer("probe"), NOW), AckStatus.DENIED)
        self.assertEqual(self.ack(ctl, op, NOW), AckStatus.APPLIED)
        probe = PlaybackReport(op, "probe", NOW, NOW + timedelta(seconds=1), 0, 1, True)
        self.assertFalse(ctl.observe(probe, self.peer("probe"), NOW))
        at = NOW + timedelta(seconds=1)
        self.assertTrue(ctl.observe(probe, self.peer("probe"), at))
        self.assertFalse(ctl.observe(probe, self.peer("probe"), at))
        self.credentials["probe"] = replace(
            self.credentials["probe"], state=CredentialState.REVOKED
        )
        self.assertEqual(ctl.status("ch1", at).observation, Observation.UNKNOWN)
        with self.assertRaises(ContractError):
            ctl.tick("ch1", NOW)

    def test_expired_apply_lease_does_not_hide_confirmed_outage_and_fallback(self):
        from vjstv.broadcast_qos import Interval, Probe, Programme, Receipt, Target, evaluate

        controller = self.control(policy=RecoveryPolicy(primary_attempts=1))
        first = controller.tick("ch1", NOW).operation
        failed = controller.tick("ch2", NOW).operation
        self.assertEqual(self.ack(controller, first, NOW), AckStatus.APPLIED)
        self.assertEqual(self.ack(controller, failed, NOW), AckStatus.APPLIED)
        later = NOW + timedelta(seconds=11)
        self.assertGreater(later, failed.expires_at)
        self.assertTrue(self.observe(controller, first, later))
        self.assertTrue(self.observe(controller, failed, later, after=0))
        recovery = later + timedelta(seconds=1)
        next_tick = controller.tick("ch2", recovery)
        self.assertEqual(next_tick.decision, "PROPOSE_FAILOVER")
        replacement = next_tick.operation
        self.assertEqual(replacement.asset_id, "ch2-fallback")
        self.assertEqual(self.ack(controller, replacement, recovery), AckStatus.APPLIED)
        self.assertIs(controller.status("ch2", recovery).observation, Observation.STARTING)
        self.assertTrue(self.observe(controller, replacement, recovery))
        end = recovery + timedelta(seconds=1)
        self.assertIs(controller.status("ch1", end).observation, Observation.LIVE)

        def target(operation, route, start, finish):
            return Target(operation, route, "host", Interval(start, finish), Programme.LIVE,
                          application=ApplyReceipt(operation, "host", True, start))

        def proof(evidence_id, operation, route, start, stop, frames):
            return Probe(Receipt(evidence_id, operation, route, "probe", stop),
                         PlaybackReport(operation, "probe", start, stop, 0, frames, True))

        targets = (target(first, "main", NOW, end), target(failed, "main", NOW, recovery),
                   target(replacement, "standby", recovery, end))
        reports = (proof("first", first, "main", later, recovery, 1),
                   proof("frozen", failed, "main", later, recovery, 0),
                   proof("restored", replacement, "standby", recovery, end, 2))
        healthy, affected = evaluate(targets, reports, as_of=end, admit=lambda *_: True)["channels"]
        self.assertEqual(healthy["incidents"], [])
        [incident] = affected["incidents"]
        self.assertEqual((incident["code"], incident["restored_route"], incident["seconds_to_restore"]),
                         ("FROZEN_VIDEO", "standby", 1))
        self.assertEqual(incident["restoration_evidence_ids"], ["restored"])
