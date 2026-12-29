import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from vjstv.contracts import EvidenceRef, Visibility
from vjstv.index import EvidenceIndex
from vjstv.memory import EngineeringMemory, EvidencePin, Record, digest


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        self.index = EvidenceIndex()
        self.ref = EvidenceRef("e1", "r1", "fixture#L1", Visibility.PUBLIC, True)
        self.text = "Heartbeat is not playback. Another statement."
        self.index.upsert(self.ref, self.text)
        self.admitted = True
        self.reviewed = True
        self.memory = EngineeringMemory(self.index, lambda _: self.admitted, lambda _: self.reviewed)
        self.record = Record("record1", "playback", "claim", "Heartbeat is not playback.",
                             (EvidencePin("e1", "r1", digest(self.text)),), "reviewer1",
                             self.now + timedelta(days=1))

    def tearDown(self):
        self.memory.close()
        self.index.close()

    def recall(self, kind="claim", now=None):
        return self.memory.recall("playback", kind, now or self.now)

    def test_append_and_recall(self):
        self.assertTrue(self.memory.append(self.record, self.now))
        self.assertFalse(self.memory.append(self.record, self.now))
        self.assertEqual(self.recall().records, (self.record,))

    def test_collision(self):
        self.memory.append(self.record, self.now)
        with self.assertRaises(ValueError):
            self.memory.append(replace(self.record, statement="Another statement."), self.now)

    def test_revision_change(self):
        self.memory.append(self.record, self.now)
        self.index.upsert(replace(self.ref, source_revision="r2"), self.text)
        self.assertFalse(self.recall().records)

    def test_same_revision_changed_content(self):
        self.memory.append(self.record, self.now)
        self.index.upsert(self.ref, self.text + " Change.")
        self.assertFalse(self.recall().records)

    def test_withdrawal_and_expiry(self):
        self.memory.append(self.record, self.now)
        self.admitted = False
        self.assertFalse(self.recall().records)
        self.admitted = True
        self.index.remove("e1")
        self.assertFalse(self.recall().records)
        self.index.upsert(self.ref, self.text)
        self.assertFalse(self.recall(now=self.now + timedelta(days=1)).records)

    def test_missing_reviewer(self):
        self.reviewed = False
        with self.assertRaises(PermissionError):
            self.memory.append(self.record, self.now)

    def test_reviewer_revocation(self):
        self.memory.append(self.record, self.now)
        self.reviewed = False
        self.assertFalse(self.recall().records)

    def test_unfounded_statement(self):
        with self.assertRaises(PermissionError):
            self.memory.append(replace(self.record, statement="Playback proved."), self.now)

    def test_conflict(self):
        self.memory.append(self.record, self.now)
        self.memory.append(replace(self.record, record_id="record2", statement="Another statement."), self.now)
        self.assertEqual(self.recall().reason, "conflicting_records")

    def test_supersession_never_revives_old(self):
        self.memory.append(self.record, self.now)
        new = replace(self.record, record_id="record2", supersedes="record1", statement="Another statement.",
                      valid_until=self.now + timedelta(minutes=1))
        self.memory.append(new, self.now)
        self.assertEqual(self.recall().records, (new,))
        self.assertFalse(self.recall(now=self.now + timedelta(minutes=2)).records)

    def test_cross_scope_supersession_denied(self):
        self.memory.append(self.record, self.now)
        with self.assertRaises(ValueError):
            self.memory.append(replace(self.record, record_id="record2", supersedes="record1", scope="other"), self.now)

    def test_failed_repair_not_recommended(self):
        repair = replace(self.record, kind="repair", patch_digest="a"*64, test_outcome="failed")
        self.memory.append(repair, self.now)
        self.assertFalse(self.recall("repair").records)

    def test_persistence_revalidates_current_grant(self):
        with tempfile.TemporaryDirectory() as d:
            path = d + "/memory.sqlite"
            m = EngineeringMemory(self.index, lambda _: True, lambda _: True, path)
            m.append(self.record, self.now)
            m.close()
            restored = EngineeringMemory(self.index, lambda _: False, lambda _: True, path)
            try:
                self.assertFalse(restored.recall("playback", "claim", self.now).records)
            finally:
                restored.close()
