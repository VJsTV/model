import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from vjstv.memory import (
    EMPTY_CHECKPOINT, EngineeringMemory, EvidencePin, Record, RepairDetails, Revocation,
    RevocationCheckpoint, RevocationLog, TrialReceipt, digest,
)
from vjstv.repo import ManifestEntry, RepositoryIndex, RepositorySnapshot
from vjstv.repo.snapshot import sha256

FIXTURE = Path(__file__).parent / "fixtures" / "engineering_repository_v1.json"


class EngineeringHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.repository = fixture["repository"]
        self.head = self.first = fixture["revision"]
        self.second = fixture["next_revision"]
        self.files = fixture["files"]
        self.changes = fixture["changes"]
        self.admitted = True
        self.reviewed = True
        self.approved_reviews = {}
        self.trials = {}
        self.runtime = {}
        self.checkpoint_path = self.directory / "owner-checkpoint.json"
        self.publish(EMPTY_CHECKPOINT)
        self.owner_events = set()
        self.ledger = self.open_ledger(self.directory / "withdrawals.sqlite")
        self.addCleanup(self.ledger.close)
        self.index = RepositoryIndex(self.directory / "repository.sqlite", self.repository,
                                     current_revision=lambda: self.head, allowed=lambda *_: True)
        self.addCleanup(self.index.close)
        self.ingest()
        self.memory = self.open_memory(self.directory / "memory.sqlite", self.ledger)
        self.addCleanup(self.memory.close)

    def ingest(self):
        selected = tuple(ManifestEntry(path, sha256(body.encode()), len(body.encode()))
                         for path, body in self.files.items())
        self.index.ingest(RepositorySnapshot(self.repository, self.head, selected),
                          lambda entry: self.files[entry.path].encode())

    def publish(self, checkpoint):
        self.checkpoint_path.write_text(json.dumps({"count": checkpoint.count, "digest": checkpoint.digest}),
                                        encoding="utf-8")

    def open_ledger(self, path):
        return RevocationLog(path, current_checkpoint=lambda: RevocationCheckpoint(
            **json.loads(self.checkpoint_path.read_text(encoding="utf-8"))),
                             owner_authorized=lambda event: event in self.owner_events)

    def open_memory(self, path, ledger, index=None):
        return EngineeringMemory(index if index is not None else self.index, lambda _: self.admitted, lambda _: self.reviewed, path,
            revocations=ledger,
            review_verified=lambda reviewer, receipt, body: self.approved_reviews.get(receipt) == (reviewer, body),
            test_verified=lambda receipt: self.trials.get(receipt.receipt_id) == receipt,
            runtime_verified=lambda receipt, pins: self.runtime.get(receipt) == pins)

    @staticmethod
    def backup(database, path):
        with sqlite3.connect(path) as target:
            database.backup(target)

    def record(self, identifier="decision-1", *, kind="decision", assertion="verified_source",
               statement="Heartbeat is not playback.", path="worker/status.js", symbol="handleStreamStatus",
               topic="playback"):
        hit = self.index.find(path=path, symbol=symbol)[0]
        ref = hit.citation.as_evidence()
        pin = EvidencePin(ref.evidence_id, ref.source_revision, digest(hit.text), ref.locator)
        return Record(identifier, "website", kind, statement, (pin,), "reviewer-a", self.now + timedelta(days=2),
                      assertion=assertion, topic=topic, valid_from=self.now, author="author-b",
                      review_receipt=f"review-{identifier}")

    def approve(self, record):
        self.approved_reviews[record.review_receipt] = (record.reviewer, record.review_digest())

    def append(self, record):
        self.approve(record)
        return self.memory.append(record, self.now)

    def repair(self, record, identifier, cause, outcome):
        patch_digest = digest(identifier)
        fixture_digest = digest("same regression fixture")
        before = TrialReceipt(f"before-{identifier}", fixture_digest, self.first, None, "failed")
        after = TrialReceipt(f"after-{identifier}", fixture_digest, self.first, patch_digest, outcome)
        details = RepairDetails("stale status", cause, "Report the current heartbeat", before, after)
        return replace(record, record_id=identifier, kind="repair", patch_digest=patch_digest,
                       test_outcome=outcome, repair=details, review_receipt=f"review-{identifier}")

    def advance(self):
        self.head = self.second
        for path, change in self.changes.items():
            if change is None:
                self.files.pop(path)
            else:
                self.files[path] = change
        self.ingest()

    def test_outdated_readme_and_historical_decisions_stay_out_of_current_recall(self):
        decision = self.record()
        self.assertTrue(self.append(decision))
        self.assertFalse(self.append(decision))
        readme = self.record("decision-doc", assertion="historical", path="README.md", symbol=None,
                             statement="The old router served playback proof.")
        self.assertTrue(self.append(readme))
        with self.assertRaises(PermissionError):
            self.append(replace(readme, record_id="misclassified", review_receipt="review-misclassified",
                                assertion="verified_source"))
        self.assertEqual(self.memory.recall("website", "decision", self.now).records, (decision,))
        self.assertEqual({entry.record.record_id: entry.status for entry in self.memory.history("website", "decision", self.now)},
                         {"decision-1": "current", "decision-doc": "historical"})
        self.advance()
        self.assertFalse(self.memory.recall("website", "decision", self.now).records)
        self.assertEqual(self.memory.history("website", "decision", self.now)[0].status, "past_source")
        current = self.record("decision-next", path="worker/status-handler.js", statement="Status contains a heartbeat timestamp.")
        self.assertTrue(self.append(replace(current, supersedes=decision.record_id)))
        self.assertEqual([entry.status for entry in self.memory.history("website", "decision", self.now)],
                         ["superseded", "historical", "current"])
        self.admitted = False
        self.assertFalse(self.memory.history("website", "decision", self.now))

    def test_conflicts_have_cited_alternatives_and_topics(self):
        first = self.record(kind="claim")
        second = self.record("claim-2", kind="claim", statement="guard(request);")
        self.append(first)
        self.append(second)
        recall = self.memory.recall("website", "claim", self.now, topic="playback")
        self.assertFalse(recall.records)
        self.assertEqual(recall.reason, "conflicting_records")
        alternatives = recall.conflicts[0].alternatives
        self.assertEqual({record.statement for record in alternatives}, {first.statement, second.statement})
        self.assertTrue(all(record.pins[0].locator.endswith("#L2-L5") for record in alternatives))
        independent = replace(second, record_id="claim-3", topic="guards", review_receipt="review-claim-3")
        self.append(independent)
        self.assertEqual(self.memory.recall("website", "claim", self.now, topic="guards").records, (independent,))

    def test_independent_reviews_runtime_receipts_and_expiry(self):
        record = self.record()
        with self.assertRaises(ValueError):
            replace(record, author=record.reviewer)
        with self.assertRaises(PermissionError):
            self.memory.append(record, self.now)
        self.approve(record)
        with self.assertRaises(PermissionError):
            self.memory.append(replace(record, statement="guard(request);"), self.now)
        runtime = replace(record, assertion="observed_runtime", runtime_receipt="runtime-1")
        self.approve(runtime)
        with self.assertRaises(PermissionError):
            self.memory.append(runtime, self.now)
        self.runtime["runtime-1"] = runtime.pins
        self.assertTrue(self.memory.append(runtime, self.now))
        self.assertFalse(self.memory.recall("website", "decision", runtime.valid_until).records)
        self.assertEqual(self.memory.history("website", "decision", runtime.valid_until)[0].status, "expired_review")
        self.reviewed = False
        self.assertFalse(self.memory.history("website", "decision", self.now))

    def test_repair_trials_distinguish_causes_and_failed_attempts(self):
        base = self.record()
        failed = self.repair(base, "repair-failed", "wrong data source", "failed")
        first = self.repair(base, "repair-one", "expired heartbeat", "passed")
        second = self.repair(replace(base, statement="guard(request);"), "repair-two", "missing guard", "passed")
        with self.assertRaises(PermissionError):
            self.append(first)
        for repair in (first, failed, second):
            for receipt in (repair.repair.before, repair.repair.after):
                self.trials[receipt.receipt_id] = receipt
            self.append(repair)
        self.assertEqual(self.memory.recall("website", "repair", self.now).records, (first, second))
        self.assertEqual([entry.status for entry in self.memory.history("website", "repair", self.now)],
                         ["failed_repair", "current", "current"])
        self.trials.pop(first.repair.before.receipt_id)
        self.assertEqual(self.memory.recall("website", "repair", self.now).records, (second,))
        with self.assertRaises(ValueError):
            replace(second.repair, after=replace(second.repair.after, fixture_digest="0" * 64))

    def test_restoring_memory_and_source_cannot_revive_withdrawn_evidence(self):
        record = self.record()
        independent = self.record("claim-doc", kind="claim", path="worker/guards.js", symbol="requireStatusReader",
                                  statement="return request.fixtureReader;")
        self.append(record)
        self.append(independent)
        self.backup(self.memory.db, self.directory / "restored-memory.sqlite")
        self.backup(self.index.db, self.directory / "restored-source.sqlite")
        self.backup(self.ledger.db, self.directory / "restored-withdrawals.sqlite")
        event = Revocation("evidence", record.pins[0].evidence_id, "owner-withdrawal-1")
        with self.assertRaises(PermissionError):
            self.ledger.revoke(event)
        self.owner_events.add(event)
        checkpoint = self.ledger.revoke(event)
        self.assertEqual(self.memory.recall("website", "claim", self.now).reason, "validation_error")
        self.publish(checkpoint)
        self.assertEqual(self.ledger.revoke(event), checkpoint)
        recovered_source = RepositoryIndex(self.directory / "restored-source.sqlite", self.repository,
                                           current_revision=lambda: self.head, allowed=lambda *_: True)
        self.addCleanup(recovered_source.close)
        restored = self.open_memory(self.directory / "restored-memory.sqlite", self.ledger, recovered_source)
        self.addCleanup(restored.close)
        self.assertFalse(restored.recall("website", "decision", self.now).records)
        self.assertFalse(restored.history("website", "decision", self.now))
        self.assertEqual(restored.recall("website", "claim", self.now).records, (independent,))
        stale = self.open_ledger(self.directory / "restored-withdrawals.sqlite")
        self.addCleanup(stale.close)
        copied_authority = self.open_memory(self.directory / "restored-memory.sqlite", stale)
        self.addCleanup(copied_authority.close)
        self.assertEqual(copied_authority.recall("website", "claim", self.now).reason, "validation_error")
        self.assertFalse(copied_authority.history("website", "decision", self.now))
        unconfigured = self.open_memory(self.directory / "restored-memory.sqlite", None)
        self.addCleanup(unconfigured.close)
        self.assertFalse(unconfigured.recall("website", "decision", self.now).records)

    def test_proposed_record_cannot_supersede_reviewed_decision(self):
        current = self.record()
        self.append(current)
        proposal = replace(current, record_id="proposal", review_receipt="review-proposal", assertion="proposed",
                           statement="guard(request);")
        with self.assertRaises(ValueError):
            self.append(replace(proposal, supersedes=current.record_id))
        self.append(proposal)
        self.assertEqual(self.memory.recall("website", "decision", self.now).records, (current,))
        self.assertEqual(self.memory.history("website", "decision", self.now)[1].status, "proposed")

    def test_repair_hints_reuse_passed_history_across_reopen_and_revision(self):
        base = self.record()
        current = self.repair(base, "repair-reviewed", "expired heartbeat", "passed")
        failed = self.repair(base, "repair-attempt", "issuer clock", "failed")
        for record in (current, failed):
            for receipt in (record.repair.before, record.repair.after):
                self.trials[receipt.receipt_id] = receipt
            self.append(record)
        self.advance()
        restored = self.open_memory(self.directory / "memory.sqlite", self.ledger)
        self.addCleanup(restored.close)
        self.assertFalse(restored.recall("website", "repair", self.now).records)
        [hint] = restored.repair_hints("website", " STALE  status ", self.now, topic="playback").examples
        self.assertEqual((hint.record, hint.status), (current, "past_source"))
        self.assertFalse(restored.repair_hints("another-site", "stale status", self.now).examples)
        self.assertFalse(restored.repair_hints("website", "stale status", current.valid_until).examples)
        event = Revocation("receipt", current.repair.after.receipt_id, "repair-withdrawal")
        self.owner_events.add(event)
        self.publish(self.ledger.revoke(event))
        self.assertFalse(restored.repair_hints("website", "stale status", self.now).examples)

    def test_conflicting_repairs_are_ambiguous_at_their_reviewed_revision(self):
        base = self.record()
        first = self.repair(base, "repair-allow", "expired heartbeat", "passed")
        second = self.repair(replace(base, statement="guard(request);"), "repair-guard", "expired heartbeat", "passed")
        for record in (first, second):
            for receipt in (record.repair.before, record.repair.after):
                self.trials[receipt.receipt_id] = receipt
            self.append(record)
        hints = self.memory.repair_hints("website", first.repair.symptom, self.now)
        self.assertEqual(hints.ambiguous_causes, ("expired heartbeat",))
        self.assertEqual(hints.examples, ())

    def test_wire_round_trip_preserves_review_binding(self):
        original = self.repair(self.record(), "repair-success", "expired heartbeat", "passed")
        wire = json.loads(original.payload())
        self.assertEqual(wire["schema_version"], "2")
        self.assertEqual(Record.parse(wire), original)
        self.assertEqual(Record.parse(wire).review_digest(), original.review_digest())
        with self.assertRaises(ValueError):
            Record.parse({**wire, "schema_version": "9"})
