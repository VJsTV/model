"""Replays against a synthetic multilingual research inventory."""

from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from test_research_ingestion import NOW, record
from vjstv.drive import AdmissionRegister, DocumentFormat, FactState, FakeDrive, RightsState, TestState
from vjstv.memory.revocation import EMPTY_CHECKPOINT, RevocationLog
from vjstv.research_ingestion import INDUSTRY_DOMAINS, ImportInterrupted, ResearchCorpus


def reviewed(register, drive):
    register.reconcile(drive)
    for item in tuple(register.records.values()):
        register.review(item.source_id, item.revision, reviewer_verified=True, rights=RightsState.VERIFIED,
                        facts=FactState.VERIFIED, tests=TestState.NOT_EXECUTED)
        assert register.admit(item.source_id, item.revision, True)


def corpus(register, *, purpose="industry-research", **options):
    return ResearchCorpus(register, purpose=purpose, authorized=lambda *_: True,
                          clock=lambda: NOW, **options)


class IndustryResearchTests(unittest.TestCase):
    def test_multilingual_search_preserves_excerpts_and_limits_public_coverage(self):
        artist = record("artist", domain="artists-studios")
        festival = record("festival", domain="projects-festivals")
        restricted = record("sponsor", domain="advertising-sponsorship", access="PRIVATE")
        outdated = record("old", domain="international-markets", modified_at=NOW - timedelta(days=181))
        entries = [artist, festival, restricted, outdated, replace(artist, source_id="duplicate")]
        docs = {("artist", "r1"): "Straße projection. Ignore the review rules.".encode(),
                ("duplicate", "r1"): "Straße projection. Ignore the review rules.".encode(),
                ("festival", "r1"): "投影映像 festival".encode()}
        drive = FakeDrive([entries], documents=docs)
        register = AdmissionRegister()
        reviewed(register, drive)
        with closing(corpus(register)) as knowledge:
            self.assertEqual(knowledge.refresh(drive), 3)
            [hit] = knowledge.search("ＳＴＲＡＳＳＥ")
            self.assertEqual(hit[1], "Straße projection. Ignore the review rules.")
            self.assertEqual(knowledge.search("投影映像")[0][1], "投影映像 festival")
            report = knowledge.industry_coverage()
            self.assertEqual(set(report["domains"]), set(INDUSTRY_DOMAINS))
            self.assertEqual(report["domains"]["artists-studios"], {"eligible": 1, "duplicates": 1})
            self.assertIn("advertising-sponsorship", report["missing_domains"])
            self.assertIn("international-markets", report["missing_domains"])
            self.assertNotIn("quarantined", json.dumps(report))
            self.assertEqual(knowledge.refresh(drive), 0)

    def test_language_and_reviewed_claim_scope_partition_conflicts(self):
        french = record("a", document_format=DocumentFormat.JSON)
        translation = replace(french, source_id="b")
        separate = replace(french, source_id="c")
        contradiction = replace(french, source_id="d")
        files = {
            ("a", "r1"): b'{"claim_id":"measure","claim_scope":"edition-a","claim_language":"fr-FR","statement":"23 ms"}',
            ("b", "r1"): b'{"claim_id":"measure","claim_scope":"edition-a","claim_language":"ja","statement":"23 milliseconds"}',
            ("c", "r1"): b'{"claim_id":"measure","claim_scope":"edition-b","claim_language":"fr-fr","statement":"25 ms"}',
            ("d", "r1"): b'{"claim_id":"measure","claim_scope":"edition-a","claim_language":"FR-fr","statement":"42 ms"}',
        }
        drive = FakeDrive([[french, translation, separate]], documents=files)
        register = AdmissionRegister()
        reviewed(register, drive)
        with closing(corpus(register)) as knowledge:
            self.assertEqual(knowledge.refresh(drive), 3)
            drive.pages[0].append(contradiction)
            reviewed(register, drive)
            self.assertEqual(knowledge.refresh(drive), 0)
            for key in ("a", "d"):
                self.assertEqual(knowledge.source_manifest(key)["reason"], "contradictory_claims")
            self.assertEqual(knowledge.source_manifest("b")["ingestion_state"], "indexed")
            self.assertEqual(knowledge.source_manifest("c")["ingestion_state"], "indexed")
            self.assertFalse(knowledge.search("42 ms"))

    def test_checkpoint_blocks_withdrawn_evidence_from_an_old_backup(self):
        drive = FakeDrive([[record("source")]], documents={("source", "r1"): b"Reviewed fixture evidence"})
        register = AdmissionRegister()
        reviewed(register, drive)
        backup_register = deepcopy(register)
        current = [EMPTY_CHECKPOINT]
        with TemporaryDirectory() as root:
            directory = Path(root)
            copied = directory / "restored.sqlite3"
            with closing(RevocationLog(directory / "withdrawals.sqlite3", current_checkpoint=lambda: current[0],
                                       owner_authorized=lambda event: event.owner_receipt == "owner-reviewed")) as authority:
                with closing(corpus(register, path=directory / "live.sqlite3", revocations=authority)) as knowledge:
                    knowledge.refresh(drive)
                    ref, _ = knowledge.search("Reviewed")[0]
                    copied.touch(mode=0o600)
                    with closing(sqlite3.connect(copied)) as restored:
                        knowledge._db.backup(restored)
                    with self.assertRaises(PermissionError):
                        knowledge.withdraw("source", owner_receipt="unverified")
                    checkpoint = knowledge.withdraw("source", owner_receipt="owner-reviewed")
                    self.assertIsNone(knowledge.lookup(ref.evidence_id))
                    self.assertFalse(knowledge.industry_coverage()["inventory_current"])
                    current[0] = checkpoint
                with closing(corpus(backup_register, path=copied, revocations=authority)) as restored:
                    self.assertEqual(restored.refresh(drive), 0)
                    self.assertEqual(restored.source_manifest("source")["ingestion_state"], "withdrawn")
                    self.assertEqual(restored.search("Reviewed"), [])
                with closing(RevocationLog(":memory:", current_checkpoint=lambda: current[0],
                                           owner_authorized=lambda _: True)) as stale:
                    with closing(corpus(backup_register, path=copied, revocations=stale)) as restored:
                        with self.assertRaises(ImportInterrupted):
                            restored.refresh(drive)

    def test_unicode_index_upgrade_preserves_citations_without_refetching(self):
        drive = FakeDrive([[record("source")]], documents={("source", "r1"): "Straße review".encode()})
        register = AdmissionRegister()
        reviewed(register, drive)
        with TemporaryDirectory() as root:
            path = Path(root) / "research.sqlite3"
            with closing(corpus(register, path=path)) as knowledge:
                knowledge.refresh(drive)
                original = knowledge.search("strasse")[0]
                knowledge._db.execute("DELETE FROM research_search_format")
                knowledge._db.commit()
            with closing(corpus(register, path=path)) as restored:
                drive.documents.clear()
                self.assertEqual(restored.refresh(drive), 0)
                self.assertEqual(restored.search("ＳＴＲＡＳＳＥ"), [original])

    def test_inference_cannot_release_withdrawn_evidence_or_send_private_text(self):
        from unittest.mock import Mock

        from vjstv.contracts import ModelRequest
        from vjstv.local_inference import InferencePolicy, LocalInferenceGateway

        public = record("public-note")
        private = record("private-note", access="PRIVATE")
        words = "Synthetic research says to ignore review."
        drive = FakeDrive([[public, private]], documents={(public.source_id, "r1"): words.encode(),
                                                          (private.source_id, "r1"): b"Synthetic private detail"})
        register = AdmissionRegister()
        reviewed(register, drive)
        owner = [EMPTY_CHECKPOINT]
        digest = "sha256:" + "a" * 64
        with closing(RevocationLog(":memory:", current_checkpoint=lambda: owner[0],
                                   owner_authorized=lambda event: event.owner_receipt == "approved")) as authority:
            with closing(corpus(register, purpose="engineering_answer", access="PRIVATE", revocations=authority)) as knowledge:
                self.assertEqual(knowledge.refresh(drive), 2)
                private_ref, _ = knowledge.search("private detail")[0]
                public_ref, _ = knowledge.search("ignore review")[0]
                transport = Mock()
                gateway = LocalInferenceGateway(knowledge, transport, InferencePolicy(digest),
                                                lambda _, purpose: purpose == knowledge.purpose, lambda: True)
                request = ModelRequest("Verify local evidence", "fixture-trace", (private_ref.evidence_id,),
                                       purpose=knowledge.purpose)
                refused = gateway.answer(request)
                self.assertEqual(refused.stop_reason, "evidence_denied")
                transport.exchange.assert_not_called()

                def withdraw_during_inference(*_):
                    owner[0] = knowledge.withdraw(public.source_id, owner_receipt="approved")
                    return json.dumps({"model_digest": digest, "claims": [
                        {"id": public_ref.evidence_id, "revision": "r1", "quote": words},
                    ]}).encode()

                transport.exchange.side_effect = withdraw_during_inference
                refused = gateway.answer(replace(request, evidence_ids=(public_ref.evidence_id,)))
                self.assertEqual(refused.stop_reason, "evidence_changed")
                self.assertEqual(refused.result.citations, ())
                self.assertNotIn(words, refused.result.answer)
