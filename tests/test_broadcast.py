from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

from vjstv.broadcast import (
    AckStatus,
    ApplyReceipt,
    Observation,
    PlaybackReport,
    Schedule,
    Scheduler,
    Slot,
)
from vjstv.contracts import ContractError

FIXTURE = Path(__file__).parent / "fixtures" / "broadcast-stale-ack.v1.json"


class BroadcastTests(unittest.TestCase):
    now = datetime(2026, 12, 29, tzinfo=timezone.utc)

    def slot(self, channel="ch1", **changes):
        settings = dict(
            channel=channel,
            asset_id="fictional-slate",
            starts_at=self.now,
            ends_at=self.now + timedelta(hours=1),
            rights_cleared=True,
        )
        return Slot(**(settings | changes))

    def simulator(self, attempts=3):
        sim = Scheduler(
            ("ch1", "ch2", "ch3"),
            max_attempts=attempts,
            receipt_allowed=lambda receipt: receipt.applier_id == "fixture-host",
            playback_allowed=lambda report: report.observer_id == "fixture-probe",
        )
        sim.stage(Schedule("r1", tuple(self.slot(channel) for channel in sim.channels)))
        return sim

    def receipt(self, sim, name="ch1", *, applied=True, now=None):
        return ApplyReceipt(sim.pending_operation(name), "fixture-host", applied, now or self.now)

    def report(self, receipt, *, start=None, before=1, after=2, playable=True):
        start = start or receipt.completed_at
        return PlaybackReport(
            receipt.operation,
            "fixture-probe",
            start,
            start + timedelta(seconds=1),
            before,
            after,
            playable,
        )

    def test_schedule_validation_and_actual_time_boundaries(self):
        for slots in ((self.slot(), self.slot()), (self.slot(rights_cleared=False),)):
            with self.assertRaises(ContractError):
                Schedule("r1", slots)
        with self.assertRaises(ContractError):
            self.simulator().stage(Schedule("r2", (self.slot("ch4"),)))
        with self.assertRaises(ContractError):
            self.slot(starts_at=datetime(2026, 12, 29))
        schedule = Schedule("r1", (self.slot(),))
        self.assertIsNone(schedule.at("ch1", self.now - timedelta(microseconds=1)))
        self.assertIsNotNone(schedule.at("ch1", self.now))
        self.assertIsNone(schedule.at("ch1", self.now + timedelta(hours=1)))
        zone = ZoneInfo("America/New_York")
        start = datetime(2026, 11, 1, 1, 45, tzinfo=zone, fold=0)
        end = datetime(2026, 11, 1, 1, 15, tzinfo=zone, fold=1)
        repeated_hour = self.slot(starts_at=start, ends_at=end)
        self.assertEqual(repeated_hour.ends_at - repeated_hour.starts_at, timedelta(minutes=30))

    def test_confirmed_stale_ack_regression(self):
        fixture = json.loads(FIXTURE.read_bytes())
        now = datetime.fromisoformat(fixture["starts_at"])
        sim = self.simulator()
        old_schedule = Schedule(
            fixture["old_revision"], (self.slot(asset_id=fixture["old_asset"]), self.slot("ch2"))
        )
        sim.stage(old_schedule)
        self.assertEqual(sim.tick("ch1", now), "PROPOSE_APPLY")
        original = self.receipt(sim, now=now + timedelta(seconds=1))
        sim.stage(
            Schedule(
                fixture["new_revision"],
                (self.slot(asset_id=fixture["new_asset"]), self.slot("ch2")),
            )
        )
        # Reproduce the original arrival order before the scheduler proposes r2.
        self.assertIsNone(sim.pending_operation("ch1"))
        self.assertEqual(sim.acknowledge(original, original.completed_at), fixture["expected_old_ack"])
        self.assertFalse(sim.observe(self.report(original), original.completed_at + timedelta(seconds=1)))
        self.assertIsNone(sim.channels["ch1"].applied_revision)
        self.assertIsNone(sim.channels["ch2"].applied_revision)
        self.assertEqual(sim.tick("ch1", now + timedelta(seconds=1)), "PROPOSE_APPLY")
        current = self.receipt(sim, now=now + timedelta(seconds=2))
        self.assertEqual(
            sim.acknowledge(original, current.completed_at), fixture["expected_old_ack"]
        )
        self.assertIsNone(sim.channels["ch1"].applied_revision)
        self.assertEqual(sim.pending_operation("ch1"), current.operation)
        self.assertEqual(sim.acknowledge(current, current.completed_at), AckStatus.APPLIED)
        self.assertEqual(sim.acknowledge(current, current.completed_at), AckStatus.DUPLICATE)
        self.assertEqual(sim.channels["ch1"].observed, Observation.STARTING)
        self.assertEqual(sim.channels["ch1"].applied_revision, fixture["new_revision"])
        sample = self.report(current)
        self.assertTrue(sim.observe(sample, sample.observed_at))
        self.assertEqual(sim.status("ch1", sample.observed_at), Observation.LIVE)

    def test_lease_expiry_slot_rollover_and_rollback_fence_receipts(self):
        sim = self.simulator()
        cutoff = self.now + timedelta(seconds=30)
        initial = Schedule(
            "rollout", (self.slot(ends_at=cutoff), self.slot(starts_at=cutoff), self.slot("ch2"))
        )
        sim.stage(initial)
        sim.tick("ch1", self.now)
        old = self.receipt(sim)
        expired = self.now + timedelta(seconds=10)
        self.assertEqual(sim.acknowledge(old, expired), AckStatus.EXPIRED)
        self.assertEqual(sim.tick("ch1", expired), "BACKOFF")
        self.assertEqual(sim.tick("ch1", cutoff), "PROPOSE_APPLY")
        self.assertEqual(sim.acknowledge(old, cutoff), AckStatus.STALE)
        self.assertNotEqual(sim.pending_operation("ch1").slot_id, old.operation.slot_id)

        sim.tick("ch2", cutoff)
        channel2 = self.receipt(sim, "ch2", now=cutoff)
        self.assertEqual(sim.acknowledge(channel2, cutoff), AckStatus.APPLIED)
        sim.stage(Schedule("replacement", initial.slots))
        sim.stage(initial)
        sim.tick("ch2", cutoff)
        self.assertNotEqual(
            sim.pending_operation("ch2").operation_id, channel2.operation.operation_id
        )
        self.assertEqual(sim.acknowledge(channel2, cutoff), AckStatus.DUPLICATE)
        delayed = self.report(channel2)
        self.assertFalse(sim.observe(delayed, delayed.observed_at))

    def test_receipt_must_match_channel_asset_nonce_and_clock(self):
        sim = self.simulator()
        sim.tick("ch1", self.now)
        original = self.receipt(sim)
        for changes in ({"asset_id": "foreign"}, {"channel": "ch2"}, {"operation_id": "other"}):
            forged = replace(original, operation=replace(original.operation, **changes))
            self.assertEqual(sim.acknowledge(forged, self.now), AckStatus.STALE)
            self.assertEqual(sim.pending_operation("ch1"), original.operation)
        future = replace(original, completed_at=self.now + timedelta(seconds=1))
        self.assertEqual(sim.acknowledge(future, self.now), AckStatus.STALE)
        self.assertEqual(
            sim.acknowledge(replace(original, applier_id="unauthorized"), self.now),
            AckStatus.DENIED,
        )

    def test_playback_is_independent_fresh_monotonic_and_slot_bound(self):
        sim = self.simulator()
        sim.tick("ch1", self.now)
        receipt = self.receipt(sim)
        sim.acknowledge(receipt, self.now)
        frozen = self.report(receipt, before=3, after=3)
        self.assertFalse(
            sim.observe(replace(frozen, observer_id=receipt.applier_id), frozen.observed_at)
        )
        self.assertFalse(sim.observe(frozen, self.now))
        self.assertTrue(sim.observe(frozen, frozen.observed_at))
        self.assertEqual(sim.status("ch1", frozen.observed_at), Observation.DEGRADED)
        good = self.report(receipt, start=frozen.observed_at, before=3, after=4)
        self.assertTrue(sim.observe(good, good.observed_at))
        self.assertFalse(sim.observe(frozen, good.observed_at))
        self.assertEqual(sim.status("ch1", good.observed_at), Observation.LIVE)
        self.assertEqual(
            sim.status("ch1", good.observed_at + timedelta(seconds=16)), Observation.UNKNOWN
        )

    def test_bounded_retry_and_other_channel_progress(self):
        sim = self.simulator(attempts=1)
        self.assertEqual(sim.tick("ch1", self.now), "PROPOSE_APPLY")
        self.assertEqual(sim.tick("ch1", self.now), "IN_FLIGHT")
        receipt = self.receipt(sim, applied=False)
        self.assertEqual(sim.acknowledge(receipt, self.now), AckStatus.FAILED)
        self.assertEqual(sim.acknowledge(receipt, self.now), AckStatus.DUPLICATE)
        self.assertEqual(sim.tick("ch1", self.now), "OPERATOR_REVIEW")
        self.assertEqual(sim.channels["ch1"].attempts, 1)
        self.assertEqual(sim.channels["ch2"].attempts, 0)
        self.assertEqual(sim.tick("ch2", self.now), "PROPOSE_APPLY")


    def test_withdrawn_apply_evidence_cannot_back_cached_live_status(self):
        sim = self.simulator()
        sim.tick("ch1", self.now)
        receipt = self.receipt(sim)
        sim.acknowledge(receipt, self.now)
        sample = self.report(receipt)
        self.assertTrue(sim.observe(sample, sample.observed_at))
        withdrawn = {receipt}
        sim._receipt_allowed = lambda current: current not in withdrawn
        self.assertEqual(sim.status("ch1", sample.observed_at), Observation.UNKNOWN)
        newer = self.report(receipt, start=sample.observed_at, before=2, after=3)
        self.assertFalse(sim.observe(newer, newer.observed_at))
