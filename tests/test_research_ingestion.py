from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from vjstv.contracts import ContractError, Decision, ModelRequest, Visibility
from vjstv.drive import (
    AdmissionRegister, DocumentFormat, FakeDrive, FactState, ResearchRecord, RevisionContent,
    RightsState, TestState,
)
from vjstv.gateway import OfflineGateway
from vjstv.google_drive import DriveEntry, GoogleDriveSource
from vjstv.memory import EngineeringMemory, EvidencePin, Record, digest
from vjstv.research_ingestion import ImportInterrupted, ResearchCorpus
from vjstv.rights import Grant, evaluate


NOW = datetime(2026, 1, 10, tzinfo=timezone.utc)


def record(source_id, **changes):
    return replace(ResearchRecord(source_id, "r1", "Synthetic document", "root", "VJsTV",
                                  access="PUBLIC", document_format=DocumentFormat.TEXT,
                                  modified_at=NOW - timedelta(days=1), domain="broadcast"), **changes)


class CountingDrive(FakeDrive):
    def __init__(self, documents):
        super().__init__([], documents={})
        self.reads = []
        self.interrupt = set()
        self.revision_race = set()
        self.set_docs(documents)

    def set_docs(self, documents):
        self.pages = [[], [row for row, _ in documents]]
        self.documents = {(row.source_id, row.revision): body for row, body in documents}

    def read_revision(self, source_id, revision, max_bytes):
        self.reads.append((source_id, revision))
        if source_id in self.interrupt:
            raise ConnectionError("synthetic interrupted transport")
        reply = super().read_revision(source_id, revision, max_bytes)
        if source_id in self.revision_race:
            return RevisionContent("unexpected", reply.content)
        return reply


class ResearchIngestionTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.register = AdmissionRegister()
        self.allowed = set()
        self.corpus = self.make_corpus(self.register)
        self.addCleanup(self.corpus.close)

    def make_corpus(self, register, **kwargs):
        return ResearchCorpus(register, purpose="engineering_answer",
                              authorized=lambda item, purpose: purpose == "engineering_answer"
                              and item.source_id in self.allowed,
                              clock=lambda: self.now, **kwargs)

    def approve(self, item, *, register=None, tests=TestState.NOT_EXECUTED):
        registry = self.register if register is None else register
        self.assertTrue(registry.review(item.source_id, item.revision, reviewer_verified=True,
                                       rights=RightsState.VERIFIED, facts=FactState.VERIFIED, tests=tests))
        self.assertTrue(registry.admit(item.source_id, item.revision, True))
        self.allowed.add(item.source_id)

    def publish(self, drive, *rows):
        self.assertEqual(self.corpus.refresh(drive), 0)
        for row in rows:
            self.approve(row)
        self.assertEqual(self.corpus.refresh(drive), len(rows))

    def test_all_formats_are_review_gated_and_traceable(self):
        fixture = json.loads((Path(__file__).parent / "fixtures" / "research_replay_v1.json").read_text())
        files = [(record(entry["id"], document_format=DocumentFormat(entry["format"]),
                         modified_at=datetime.fromisoformat(fixture["modified_at"])), entry["body"].encode())
                 for entry in fixture["documents"]]
        drive = CountingDrive(files)
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertEqual(drive.reads, [])
        for row, _ in files:
            self.approve(row)
        self.assertEqual(self.corpus.refresh(drive), 5)
        for entry in fixture["documents"]:
            with self.subTest(format=entry["format"]):
                [(ref, _)] = self.corpus.search(entry["query"])
                self.assertEqual(ref.locator, entry["id"] + entry["locator"])
                self.assertEqual(ref.source_revision, "r1")
                receipt = self.corpus.source_manifest(entry["id"])
                self.assertEqual(receipt["sha256"], sha256(entry["body"].encode()).hexdigest())
                self.assertEqual(receipt["source"]["tests"], "NOT_EXECUTED")
        self.assertEqual(self.register.records["markdown"].tests, TestState.NOT_EXECUTED)
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertEqual(len(drive.reads), 5)
        ref, _ = self.corpus.search("synthetic frames")[0]
        answer = OfflineGateway(self.corpus).answer(ModelRequest("Which frames?", "demo-trace", (ref.evidence_id,)))
        self.assertEqual(answer.citations, (ref.evidence_id,))
        self.assertIn("confirm the canary", answer.answer)

    def test_duplicate_search_results_keep_independent_provenance(self):
        a, b = record("a"), record("b")
        drive = CountingDrive([(a, b"Shared claim\r\n"), (b, b"Shared claim\n")])
        self.publish(drive, a, b)
        [(first, _)] = self.corpus.search("shared claim")
        self.assertEqual(first.locator, "a#L1-L1")
        self.assertEqual(self.corpus.coverage(["broadcast", "licensing"]), {
            "schema_version": "1", "inventory_current": True,
            "domains": {"broadcast": {"eligible": 1, "duplicates": 1, "stale": 0, "quarantined": 0},
                        "licensing": {"eligible": 0, "duplicates": 0, "stale": 0, "quarantined": 0}},
            "missing_domains": ["licensing"],
        })
        self.corpus.withdraw("a")
        self.assertIsNone(self.corpus.lookup(first.evidence_id))
        [(second, _)] = self.corpus.search("shared claim")
        self.assertEqual(second.locator, "b#L1-L1")

    def test_revision_change_restriction_move_and_removal_purge_old_index(self):
        current = record("one")
        drive = CountingDrive([(current, b"First observations")])
        self.publish(drive, current)
        ref, _ = self.corpus.search("first")[0]
        moved = replace(current, parent_id="subfolder", revision="r2")
        drive.set_docs([(moved, b"Updated observations")])
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertIsNone(self.corpus.lookup(ref.evidence_id))
        self.assertEqual(self.corpus.search("first"), [])
        self.approve(moved)
        self.assertEqual(self.corpus.refresh(drive), 1)
        ref, _ = self.corpus.search("updated")[0]
        restricted = replace(moved, access="RESTRICTED")
        drive.set_docs([(restricted, b"Updated observations")])
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertIsNone(self.corpus.lookup(ref.evidence_id))
        self.approve(restricted)
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertEqual(len(drive.reads), 2)
        drive.set_docs([])
        self.corpus.refresh(drive)
        self.assertEqual(self.corpus.source_manifest("one")["ingestion_state"], "removed")
        self.assertEqual(self.corpus._db.execute("SELECT COUNT(*) FROM research_chunk").fetchone()[0], 0)

    def test_authorization_and_freshness_checked_currently(self):
        item = record("one")
        drive = CountingDrive([(item, b"Independent observation")])
        self.publish(drive, item)
        ref, _ = self.corpus.search("independent")[0]
        self.allowed.clear()
        self.assertIsNone(self.corpus.lookup(ref.evidence_id))
        self.assertEqual(self.corpus.search("independent"), [])
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertEqual(self.corpus.source_manifest("one")["reason"], "unauthorized")
        self.allowed.add("one")
        self.assertEqual(self.corpus.refresh(drive), 1)
        self.now += timedelta(days=181)
        self.assertIsNone(self.corpus.lookup(ref.evidence_id))
        self.assertEqual(self.corpus.coverage(["broadcast"])["domains"]["broadcast"]["stale"], 1)
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertEqual(self.corpus.source_manifest("one")["reason"], "stale_source")

    def test_malformed_incomplete_inconsistent_and_excessive_inputs_are_quarantined(self):
        cases = (
            (record("duplicate-json", document_format=DocumentFormat.JSON), b'{"x":1,"x":2}', "duplicate_json_field"),
            (record("bad-csv", document_format=DocumentFormat.CSV), b'a,b\n"unclosed', "malformed_document"),
            (record("bad-tsv", document_format=DocumentFormat.TSV), b'a\tb\nmissing', "incomplete_table_row"),
            (record("invalid-utf8"), b'\xff', "invalid_utf8"),
            (record("empty"), b"   ", "empty_document"),
            (record("too-large"), b"x" * (256 * 1024 + 1), "invalid_source_receipt"),
            (record("missing-domain", domain="unclassified"), b"Unclassified", "incomplete_metadata"),
            (record("checksum", sha256="0" * 64), b"Wrong checksum", "checksum_mismatch"),
            (record("race"), b"Outdated reply", "revision_mismatch"),
            (record("missing-claim", document_format=DocumentFormat.JSON), b'{"claim_id":"test"}', "incomplete_claim"),
        )
        drive = CountingDrive([(row, body) for row, body, _ in cases])
        drive.revision_race.add("race")
        self.corpus.refresh(drive)
        for row, _, _ in cases:
            self.approve(row)
        self.assertEqual(self.corpus.refresh(drive), 0)
        for row, _, reason in cases:
            with self.subTest(source=row.source_id):
                self.assertEqual(self.corpus.source_manifest(row.source_id)["reason"], reason)
        self.assertNotIn(("missing-domain", "r1"), drive.reads)
        self.assertEqual(self.corpus._db.execute("SELECT COUNT(*) FROM research_chunk").fetchone()[0], 0)
        drive.reads.clear()
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertNotIn(("duplicate-json", "r1"), drive.reads)
        self.corpus.refresh(drive, retry_quarantined=True)
        self.assertIn(("duplicate-json", "r1"), drive.reads)

    def test_conflict_quarantines_both_until_withdrawal(self):
        a = record("a", document_format=DocumentFormat.JSON)
        b = record("b", document_format=DocumentFormat.CSV)
        drive = CountingDrive([(a, b'{"claim_id":"incident","statement":"Signal advanced"}'),
                               (b, b"claim_id,statement\nincident,Signal frozen")])
        self.corpus.refresh(drive)
        self.approve(a)
        self.approve(b)
        self.assertEqual(self.corpus.refresh(drive), 0)
        for source in ("a", "b"):
            self.assertEqual(self.corpus.source_manifest(source)["reason"], "contradictory_claims")
        self.assertEqual(self.corpus.search("signal"), [])
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.corpus.withdraw("b")
        self.assertEqual(self.corpus.refresh(drive), 1)
        [(ref, text)] = self.corpus.search("signal")
        self.assertEqual(ref.locator, "a#")
        self.assertIn("advanced", text)

    def test_interrupted_reads_resume_without_reimport_and_withhold_partial_results(self):
        a, b = record("a"), record("b")
        drive = CountingDrive([(a, b"First insight"), (b, b"Second insight")])
        self.corpus.refresh(drive)
        self.approve(a)
        self.approve(b)
        drive.interrupt.add("b")
        with self.assertRaisesRegex(ImportInterrupted, "document read interrupted"):
            self.corpus.refresh(drive)
        self.assertFalse(self.corpus.coverage(["broadcast"])["inventory_current"])
        self.assertEqual(self.corpus.search("insight"), [])
        drive.interrupt.clear()
        self.assertEqual(self.corpus.refresh(drive), 1)
        self.assertEqual(drive.reads, [("a", "r1"), ("b", "r1"), ("b", "r1")])
        self.assertEqual(len(self.corpus.search("insight")), 2)

    def test_same_revision_cannot_reappear_with_new_bytes(self):
        item = record("one")
        drive = CountingDrive([(item, b"Original statement")])
        self.publish(drive, item)
        self.allowed.clear()
        self.corpus.refresh(drive)
        self.allowed.add("one")
        drive.set_docs([(item, b"Replacement statement")])
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertEqual(self.corpus.source_manifest("one")["reason"], "revision_checksum_changed")
        self.assertEqual(self.corpus.search("replacement"), [])

    def test_withdrawal_during_fetch_prevents_parsing_and_indexing(self):
        item = record("one")
        register = self.register

        class WithdrawnOnRead(CountingDrive):
            def read_revision(self, source_id, revision, max_bytes):
                reply = super().read_revision(source_id, revision, max_bytes)
                register.withdraw(source_id)
                return reply

        drive = WithdrawnOnRead([(item, b"Withdrawn research")])
        self.corpus.refresh(drive)
        self.approve(item)
        self.assertEqual(self.corpus.refresh(drive), 0)
        self.assertEqual(self.corpus.source_manifest("one")["ingestion_state"], "withdrawn")
        self.assertEqual(self.corpus._db.execute("SELECT COUNT(*) FROM research_revision").fetchone()[0], 0)
        self.assertEqual(self.corpus.search("withdrawn"), [])

    def test_index_write_failure_rolls_back_document_and_revision_receipt(self):
        item = record("one")
        drive = CountingDrive([(item, b"Atomic document")])
        self.corpus.refresh(drive)
        self.approve(item)
        self.corpus._db.execute("""
            CREATE TRIGGER synthetic_interrupt BEFORE INSERT ON research_chunk
            BEGIN SELECT RAISE(ABORT, 'synthetic write interruption'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.corpus.refresh(drive)
        self.assertFalse(self.corpus.coverage(["broadcast"])["inventory_current"])
        self.assertEqual(self.corpus._db.execute("SELECT COUNT(*) FROM research_revision").fetchone()[0], 0)
        self.assertEqual(self.corpus.source_manifest("one")["reason"], "awaiting_import")
        self.corpus._db.execute("DROP TRIGGER synthetic_interrupt")
        self.assertEqual(self.corpus.refresh(drive), 1)

    def test_withdrawal_invalidates_downstream_engineering_memory(self):
        item = record("one")
        drive = CountingDrive([(item, b"Observed synthetic frame")])
        self.publish(drive, item)
        ref, text = self.corpus.search("synthetic frame")[0]
        memory = EngineeringMemory(self.corpus, authorized=lambda _: True, reviewer_authorized=lambda _: True)
        self.addCleanup(memory.close)
        claim = Record("claim", "broadcast", "claim", text,
                       (EvidencePin(ref.evidence_id, ref.source_revision, digest(text)),),
                       "reviewer", self.now + timedelta(days=1))
        self.assertTrue(memory.append(claim, self.now))
        self.assertEqual(memory.recall("broadcast", "claim", self.now).records, (claim,))
        self.corpus.withdraw(item.source_id)
        self.assertEqual(memory.recall("broadcast", "claim", self.now).records, ())

    def test_withdrawal_survives_reopen_in_fresh_register(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "corpus.sqlite3"
            item = record("private", access="PRIVATE")
            drive = CountingDrive([(item, b"Fictional restricted observation")])
            local = self.make_corpus(self.register, access="PRIVATE", path=path)
            try:
                local.refresh(drive)
                self.approve(item)
                self.assertEqual(local.refresh(drive), 1)
                [(ref, _)] = local.search("observation")
                self.assertIs(ref.classification, Visibility.PRIVATE)
                self.assertTrue(OfflineGateway(local).answer(ModelRequest("question", "trace", (ref.evidence_id,))).abstained)
                local.withdraw(item.source_id)
                self.assertEqual(local._db.execute("SELECT count(*) FROM research_fts WHERE research_fts MATCH 'observation'").fetchone()[0], 0)
            finally:
                local.close()
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            register = AdmissionRegister()
            reopened = self.make_corpus(register, access="PRIVATE", path=path)
            try:
                self.assertEqual(reopened.refresh(drive), 0)
                self.assertFalse(register.admit("private", "r1", True))
                self.assertIsNone(reopened.lookup(ref.evidence_id))
                self.assertEqual(len(drive.reads), 1)
            finally:
                reopened.close()
            with self.assertRaisesRegex(ContractError, "bound to another purpose or access class"):
                self.make_corpus(AdmissionRegister(), access="PUBLIC", path=path)

    def test_scoped_drive_connector_and_current_rights_integration(self):
        item = record("one")
        now = self.now
        grant = Grant("one", "analyze", "*", now + timedelta(days=1), "grant1", True)
        grants = {"one": grant}
        requests = []

        class Reader:
            def list_children(self, parent_id, cursor):
                return [DriveEntry(item)], None

            def read_revision(self, root_id, source_id, revision, max_bytes):
                requests.append((root_id, source_id, revision))
                return RevisionContent(revision, b"Synthetic local Drive export")

        corpus = ResearchCorpus(self.register, purpose="engineering_answer", clock=lambda: self.now,
                                authorized=lambda row, purpose: purpose == "engineering_answer"
                                and evaluate(tuple(grants.values()), row.source_id, "analyze", "GB", self.now).result
                                is Decision.ALLOW)
        self.addCleanup(corpus.close)
        source = GoogleDriveSource(Reader(), "root")
        self.assertEqual(corpus.refresh(source), 0)
        self.assertEqual(requests, [])
        self.approve(item)
        self.assertEqual(corpus.refresh(source), 1)
        self.assertEqual(requests, [("root", "one", "r1")])
        ref, _ = corpus.search("drive export")[0]
        grants.clear()
        self.assertIsNone(corpus.lookup(ref.evidence_id))
        self.assertEqual(corpus.refresh(source), 0)
        self.assertEqual(corpus.source_manifest("one")["reason"], "unauthorized")
