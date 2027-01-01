from dataclasses import replace
from datetime import timedelta
import json
import unittest

from evals.broadcast.playback_qos import FIXTURE, admit_fixture, load, run
from vjstv.broadcast_qos import Interval, Probe, Startup, evaluate
from vjstv.contracts import ContractError


class PlaybackQoSTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_bytes())
        self.targets, self.rows, self.as_of = load(self.fixture)

    def evaluate(self, targets=None, rows=None, admit=admit_fixture):
        return evaluate(
            self.targets if targets is None else targets,
            self.rows if rows is None else rows,
            as_of=self.as_of, admit=admit,
        )

    def test_synthetic_delivery_outage_and_failover(self):
        report = run(self.fixture)
        first, affected, replay = report["channels"]
        self.assertEqual(first["coverage"], 1)
        self.assertEqual(first["incidents"], [])
        self.assertEqual(replay["targets"][0]["programme"], "REPLAY")
        self.assertEqual(affected["availability"], 0.5)
        self.assertEqual(affected["coverage"], 0.9)
        self.assertEqual(affected["startup_delays_seconds"], [2])
        self.assertEqual((affected["buffer_episodes"], affected["buffering_seconds"]), (1, 2))
        self.assertEqual(affected["frozen_seconds"], 4)
        self.assertEqual(affected["unexpected_silent_seconds"], 2)
        self.assertEqual(affected["recording_gap_seconds"], 4)
        self.assertEqual(affected["recording_unknown_seconds"], 6)
        self.assertEqual(affected["recording_verified_seconds"], 10)
        outage, recording, silence, failover = affected["incidents"]
        self.assertEqual((outage["code"], outage["seconds_to_restore"]), ("DELIVERY_SUSPECT", 8))
        self.assertIn("ch2-cdn", outage["opening_evidence_ids"])
        self.assertNotIn("future-tick", outage["opening_evidence_ids"])
        self.assertEqual(outage["restoration_evidence_ids"], ["b-resume"])
        self.assertEqual((recording["code"], recording["seconds_to_restore"]), ("RECORDING_GAP", 10))
        self.assertEqual(silence["code"], "UNEXPECTED_SILENCE")
        self.assertEqual((failover["restored_revision"], failover["restored_route"]), ("r2", "standby"))
        self.assertEqual(report["rejected_evidence"], {
            "FUTURE": 1, "STALE_RECEIPT": 2, "WRONG_ROUTE_OR_OPERATION": 1,
        })

    def test_healthy_components_cannot_substitute_for_independent_playback(self):
        target = self.targets[1]
        rows = [row for row in self.rows if not isinstance(row, Probe)]
        result = self.evaluate([target], rows)["channels"][0]
        self.assertEqual(result["unknown_seconds"], 16)
        self.assertEqual(result["coverage"], 0)
        self.assertEqual(result["verified_unavailable_seconds"], 0)
        self.assertEqual(result["targets"][0]["components"]["API"]["health"], "HEALTHY")
        self.assertEqual(result["targets"][0]["components"]["SCHEDULER"]["signals"][0]["reason"], "missing_kv")
        self.assertFalse(any(row["code"] == "DELIVERY_SUSPECT" for row in result["incidents"]))

    def test_overlapping_duplicate_and_conflicting_playback(self):
        target = self.targets[0]
        first, second = self.rows[:2]
        conflicting = replace(
            first,
            receipt=replace(first.receipt, evidence_id="disputed"),
            report=replace(first.report, started_at=first.report.started_at + timedelta(seconds=5),
                           frames_after=0),
        )
        result = self.evaluate([target], [second, first, conflicting, first])["channels"][0]
        self.assertEqual(result["verified_playable_seconds"], 15)
        self.assertEqual(result["unknown_breakdown_seconds"]["conflicting"], 5)
        self.assertEqual(result["frozen_seconds"], 0)
        self.assertEqual(result["incidents"], [])
        with self.assertRaises(ContractError):
            self.evaluate([target], [first, replace(conflicting, receipt=first.receipt)])

    def test_reporter_independence_revocation_and_revision_fencing(self):
        target = self.targets[0]
        first = self.rows[0]
        from_host = replace(
            first, receipt=replace(first.receipt, reporter_id=target.applier_id),
            report=replace(first.report, observer_id=target.applier_id),
        )
        report = self.evaluate([target], [from_host], admit=lambda *_: True)
        self.assertEqual(report["rejected_evidence"], {"NOT_ADMITTED": 1})
        original = self.evaluate([target], [first], admit=lambda *args: args[-1] < self.as_of)
        self.assertEqual(original["channels"][0]["verified_playable_seconds"], 0)
        changed = replace(target, operation=replace(target.operation, revision="r2"))
        self.assertEqual(
            self.evaluate([changed], [first])["rejected_evidence"],
            {"WRONG_ROUTE_OR_OPERATION": 1},
        )

    def test_unobserved_interval_does_not_close_incident_or_recording_gap(self):
        target = self.targets[1]
        rows = [row for row in self.rows if row.receipt.evidence_id in {"b-frozen", "record-gap"}]
        report = self.evaluate([target], rows)["channels"][0]
        self.assertEqual(report["unknown_seconds"], 12)
        self.assertEqual(report["recording_unknown_seconds"], 12)
        self.assertEqual({row["code"] for row in report["incidents"]}, {"FROZEN_VIDEO", "RECORDING_GAP"})
        self.assertTrue(all(row["restored_at"] is None for row in report["incidents"]))

    def test_counter_reset_and_startup_without_verified_first_picture(self):
        row = self.rows[0]
        reset = replace(
            row, report=replace(row.report, frames_before=500),
            startup=Startup("attempt", row.report.started_at),
        )
        report = self.evaluate([self.targets[0]], [reset])["channels"][0]
        self.assertEqual(report["unknown_breakdown_seconds"]["counter_reset"], 10)
        self.assertEqual(report["startup_without_verified_first_frame"], 1)
        with self.assertRaises(ContractError):
            replace(reset, startup=Startup("attempt", row.report.started_at, row.report.observed_at))

    def test_target_clipping_overlap_rejection_and_order_independence(self):
        target = self.targets[0]
        narrower = replace(target, interval=Interval(target.interval.start + timedelta(seconds=5),
                                                     target.interval.end))
        normal = self.evaluate([narrower], self.rows[:2])
        self.assertEqual(normal["channels"][0]["verified_playable_seconds"], 15)
        self.assertEqual(normal, self.evaluate([narrower], reversed(self.rows[:2])))
        self.assertEqual(self.evaluate(), self.evaluate(reversed(self.targets), reversed(self.rows)))
        with self.assertRaises(ContractError):
            self.evaluate([target, narrower], [])

    def test_apply_lease_does_not_end_observation_of_the_matching_installed_operation(self):
        from vjstv.broadcast import ApplyReceipt

        original = self.targets[0]
        operation = replace(original.operation, expires_at=original.interval.start + timedelta(seconds=4))
        application = ApplyReceipt(operation, original.applier_id, True,
                                   original.interval.start + timedelta(seconds=1))
        before, later = (replace(row, receipt=replace(row.receipt, operation=operation),
                                 report=replace(row.report, operation=operation)) for row in self.rows[:2])
        without = self.evaluate([replace(original, operation=operation)], [later])
        self.assertEqual(without["rejected_evidence"], {"OUTSIDE_OPERATION": 1})
        installed = self.evaluate([replace(original, operation=operation, application=application)],
                                  [before, later])
        self.assertEqual(installed["channels"][0]["verified_playable_seconds"], 10)
        self.assertEqual(installed["rejected_evidence"], {"NOT_ADMITTED": 1})
        with self.assertRaises(ContractError):
            replace(original, operation=operation, application=replace(application, applier_id="wrong-host"))

    def test_recording_checksums_are_separate_from_continuity(self):
        from hashlib import sha256
        from io import BytesIO

        from vjstv.broadcast_qos import Recording, verify_recording
        from vjstv.media_assets import Integrity

        target = self.targets[1]
        valid, unreadable = (row for row in self.rows if isinstance(row, Recording)
                             and row.receipt.operation == target.operation)
        expected = Integrity(sha256(b"synthetic recording").hexdigest(), len(b"synthetic recording"))
        bad = verify_recording(replace(valid, expected=expected), BytesIO(b"corrupt"))
        recovered = verify_recording(replace(unreadable, expected=expected, continuous=True),
                                     BytesIO(b"synthetic recording"))
        [summary] = self.evaluate([target], [bad, recovered])["channels"]
        self.assertEqual(summary["recording_verified_seconds"], 10)
        self.assertEqual(summary["recording_corrupt_seconds"], 6)
        self.assertEqual(summary["recording_checksum_verified_seconds"], 4)
        [incident] = summary["incidents"]
        self.assertEqual(incident["code"], "RECORDING_INTEGRITY_FAILURE")
        self.assertEqual(incident["restoration_evidence_ids"], [recovered.receipt.evidence_id])

    def test_incident_rehearsal_separates_layers_and_requires_viewer_recovery(self):
        from evals.broadcast.diagnosis_rehearsal import FIXTURE, run

        rehearsal = run(json.loads(FIXTURE.read_bytes()))
        self.assertEqual(rehearsal["matched"], 8)
        self.assertTrue(all(case["seconds_to_detect"] == 1 and case["seconds_to_restore"] == 4
                            for case in rehearsal["cases"]))
        self.assertTrue(all(case["restoration_evidence_ids"] == ["player-recovery"]
                            for case in rehearsal["cases"]))

    def test_evidence_authority_failure_leaves_no_confirmed_playback(self):
        def unavailable(*_):
            raise OSError("synthetic authority outage")

        result = self.evaluate([self.targets[0]], self.rows[:2], admit=unavailable)
        self.assertEqual(result["channels"][0]["verified_playable_seconds"], 0)
        self.assertEqual(result["rejected_evidence"], {"NOT_ADMITTED": 2})
