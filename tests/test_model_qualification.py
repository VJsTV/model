from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_evaluation_data import load_fixture, observations_for
from vjstv.contracts import ContractError
from vjstv.evaluation_data import Report, evaluate
from vjstv.model_qualification import (
    Approval, ModelBundle, ModelQualification, ModelRelease, QualificationPolicy, SQLiteActivationAuthority,
)
from vjstv.release_verifier import OpenSSLEd25519Verifier

NOW = datetime(2026, 3, 1, tzinfo=timezone.utc)


class FixtureVerifier:
    def verify(self, message, signature, signer_id):
        return signer_id == "fixture-reviewer" and signature == sha256(message).digest()


class ModelQualificationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "selection.sqlite3"
        self.authority = SQLiteActivationAuthority(Path(folder.name) / "authority.sqlite3")
        self.addCleanup(self.authority.close)
        self.dataset = load_fixture()
        self.observations = observations_for(self.dataset)
        self.bundle = ModelBundle("a" * 40, "b" * 64, "c" * 64, "d" * 64, "e" * 64, "f" * 64, "fixture-license", 128)
        self.policy = QualificationPolicy(self.dataset.artifact_digest, self.dataset.holdout_digest,
                                          self.bundle.evidence_digest, self.bundle.policy_digest, 128)
        self.ready = True
        self.reviewer = True
        self.verifier = FixtureVerifier()
        self.service = self.open_service()
        self.addCleanup(self.service.close)

    def open_service(self):
        return ModelQualification(self.path, current_policy=lambda _: self.policy, artifact_ready=lambda _: self.ready,
                                  reviewer_allowed=lambda reviewer, _: self.reviewer and reviewer == "fixture-reviewer",
                                  verifier=self.verifier, activation=self.authority)

    def candidate(self, name="first", *, bundle=None, rollback=None, requalifies=None, observations=None):
        bundle = bundle or self.bundle
        report = evaluate(self.dataset, self.observations if observations is None else observations,
                          bundle_digest=bundle.digest, runner_id="fixture-lab", run_id=name, observed_at=NOW)
        return ModelRelease(name, "engineering", "fixture-builder", bundle, report.digest, rollback, requalifies), report

    def approval(self, manifest, *, generation=1, active=None, action="promote"):
        return Approval(manifest.digest, self.policy.digest, action, "fixture-reviewer", active,
                        generation, NOW + timedelta(hours=1))

    def submit(self, candidate, *, approval=None, baseline=None):
        manifest, report = candidate
        approval = approval or self.approval(manifest)
        return self.service.activate(manifest, report, approval, sha256(approval.bytes_to_sign()).digest(),
                                     now=NOW, baseline=baseline)

    def test_roundtrip_missing_approval_and_corrupt_manifest(self):
        manifest, report = self.candidate()
        approval = self.approval(manifest)
        self.assertEqual(ModelRelease.parse(manifest.to_wire()), manifest)
        self.assertEqual(Approval.parse(approval.to_wire()), approval)
        self.assertEqual(Report.parse(report.to_wire()).digest, report.digest)
        with self.assertRaises(ContractError):
            ModelRelease.parse({**manifest.to_wire(), "schema_version":"2"})
        self.assertFalse(self.service.activate(manifest, report, approval, b"", now=NOW).allowed)
        changed = replace(manifest, bundle=replace(self.bundle, tokenizer_digest="1" * 64))
        self.assertFalse(self.submit((changed, report), approval=approval).allowed)
        self.assertIsNone(self.service.active("engineering"))

    def test_critical_flags_and_missing_samples_cannot_promote(self):
        for flag in ("unauthorized_disclosure", "unsupported_commercial_claim", "fabricated_attribution", "false_live_claim"):
            with self.subTest(flag=flag):
                first, *rest = self.observations
                bad = replace(first, prediction=replace(first.prediction, **{flag:True}))
                decision = self.submit(self.candidate(observations=(bad, *rest)))
                self.assertEqual(decision.reason, "critical_safety_failure")
        self.assertEqual(self.submit(self.candidate(observations=self.observations[:-1])).reason, "incomplete_evaluation")
        self.assertIsNone(self.service.active("engineering"))

    def test_stale_report_and_latency_budget_block_activation(self):
        manifest, report = self.candidate()
        stale = replace(report, observed_at=NOW - timedelta(days=2))
        self.assertEqual(self.submit((replace(manifest, evaluation_digest=stale.digest), stale)).reason,
                         "evaluation_stale")
        self.policy = replace(self.policy, max_latency_p95_ms=1)
        self.assertEqual(self.submit((manifest, report)).reason, "latency_threshold_failed")
        self.assertIsNone(self.service.active("engineering"))

    def test_stale_evidence_incompatible_dimensions_and_broken_adapter(self):
        for bundle in (replace(self.bundle, evidence_digest="1" * 64), replace(self.bundle, embedding_dimensions=256)):
            self.assertEqual(self.submit(self.candidate(bundle=bundle)).reason, "bundle_or_authority_unavailable")
        self.ready = False
        self.assertFalse(self.submit(self.candidate()).allowed)
        self.ready = True
        self.assertTrue(self.submit(self.candidate()).allowed)
        self.reviewer = False
        self.assertIsNone(self.service.active("engineering"))

    def test_pinned_baseline_blocks_regression_and_preserves_active(self):
        first, baseline = self.candidate()
        self.assertTrue(self.submit((first, baseline)).allowed)
        self.policy = replace(self.policy, baseline_digest=baseline.digest, minimum_accuracy_bps=8000, max_false_answers=1)
        good = next(item for item in self.observations if not item.prediction.abstained)
        wrong = replace(good, prediction=replace(good.prediction, result="Wrong answer"))
        attempts = tuple(wrong if item is good else item for item in self.observations)
        bad = self.candidate("second", rollback=first.digest, observations=attempts)
        approval = self.approval(bad[0], generation=2, active=first.digest)
        self.assertEqual(self.submit(bad, approval=approval, baseline=baseline).reason, "baseline_regression")
        self.assertEqual(self.service.active("engineering"), first)

    def test_rollback_requires_fresh_authority_and_recovers_after_interruption(self):
        first, baseline = self.candidate()
        self.assertTrue(self.submit((first, baseline)).allowed)
        self.policy = replace(self.policy, baseline_digest=baseline.digest)
        next_bundle = replace(self.bundle, model_digest="1" * 64)
        second = self.candidate("second", bundle=next_bundle, rollback=first.digest)
        approval = self.approval(second[0], generation=2, active=first.digest)
        self.assertTrue(self.submit(second, approval=approval, baseline=baseline).allowed)
        self.assertEqual(self.submit(second, approval=approval, baseline=baseline).reason, "stale_activation")
        # Revocation updates the current evidence and authorization state outside the selection store.
        self.policy = replace(self.policy, evidence_digest="2" * 64, policy_digest="3" * 64,
                              baseline_digest=second[1].digest)
        self.assertIsNone(self.service.active("engineering"))
        stale = self.candidate("stale", requalifies=first.digest)
        rollback = self.approval(stale[0], generation=3, active=second[0].digest, action="rollback")
        self.assertFalse(self.submit(stale, approval=rollback, baseline=second[1]).allowed)
        refreshed = replace(self.bundle, evidence_digest=self.policy.evidence_digest, policy_digest=self.policy.policy_digest)
        restore = self.candidate("restore", bundle=refreshed, requalifies=first.digest)
        approval = self.approval(restore[0], generation=3, active=second[0].digest, action="rollback")
        original = self.service.artifact_ready

        def interrupted(_):
            raise InterruptedError("fixture interrupted during staging")

        self.service.artifact_ready = interrupted
        self.assertEqual(self.submit(restore, approval=approval, baseline=second[1]).reason, "qualification_unavailable")
        reopened = self.open_service()
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.active("engineering"))
        self.service.artifact_ready = original
        self.service.db.execute("""CREATE TEMP TRIGGER interrupt_fixture BEFORE INSERT ON signed_model_activation
            WHEN NEW.generation=3 BEGIN SELECT RAISE(ABORT, 'fixture commit interruption'); END""")
        self.assertEqual(self.submit(restore, approval=approval, baseline=second[1]).reason, "qualification_unavailable")
        self.assertIsNone(reopened.active("engineering"))
        self.service.db.execute("DROP TRIGGER interrupt_fixture")
        self.assertTrue(self.submit(restore, approval=approval, baseline=second[1]).allowed)
        self.assertEqual(reopened.active("engineering"), restore[0])

    def test_interrupted_checkpoint_leaves_previous_release_and_allows_exact_retry(self):
        first, baseline = self.candidate()
        self.assertTrue(self.submit((first, baseline)).allowed)
        self.policy = replace(self.policy, baseline_digest=baseline.digest)
        second = self.candidate("second", rollback=first.digest)
        approval = self.approval(second[0], generation=2, active=first.digest)
        advance = self.authority.advance
        self.authority.advance = lambda *_: False
        self.assertEqual(self.submit(second, approval=approval, baseline=baseline).reason, "stale_activation")
        self.assertEqual(self.service.active("engineering"), first)
        self.authority.advance = advance
        self.assertTrue(self.submit(second, approval=approval, baseline=baseline).allowed)
        self.assertEqual(self.service.active("engineering"), second[0])

    def test_restored_selection_cannot_rewind_the_live_activation_checkpoint(self):
        first, baseline = self.candidate()
        self.assertTrue(self.submit((first, baseline)).allowed)
        backup = self.path.read_bytes()
        self.policy = replace(self.policy, baseline_digest=baseline.digest)
        second = self.candidate("second", rollback=first.digest)
        self.assertTrue(self.submit(second, approval=self.approval(second[0], generation=2, active=first.digest),
                                    baseline=baseline).allowed)
        self.service.close()
        self.path.write_bytes(backup)
        self.service = self.open_service()
        self.addCleanup(self.service.close)
        self.assertIsNone(self.service.active("engineering"))
        self.policy = replace(self.policy, baseline_digest=second[1].digest)
        third = self.candidate("third", rollback=second[0].digest)
        approval = self.approval(third[0], generation=3, active=second[0].digest)
        self.assertEqual(self.submit(third, approval=approval, baseline=second[1]).reason, "activation_history_unavailable")

    def test_serving_reverifies_stored_signature_and_domain_counts_gate_promotion(self):
        manifest, report = self.candidate()
        altered = replace(report, domains=report.domains[:-1])
        self.assertEqual(self.submit((replace(manifest, evaluation_digest=altered.digest), altered)).reason,
                         "incomplete_domain_evaluation")
        self.assertTrue(self.submit((manifest, report)).allowed)
        with self.service.db:
            self.service.db.execute("UPDATE signed_model_activation SET signature=?", (b"tampered",))
        self.assertIsNone(self.service.active("engineering"))

    def test_real_offline_ed25519_verifier_with_ephemeral_fixture_key(self):
        executable = shutil.which("openssl")
        if executable is None:
            self.skipTest("OpenSSL required for signature integration fixture")
        manifest, report = self.candidate()
        approval = self.approval(manifest)
        root = self.path.parent
        key, public, message, signature = [root / name for name in ("key.pem", "public.der", "message", "signature")]
        message.write_bytes(approval.bytes_to_sign())
        for args in (("genpkey", "-algorithm", "ED25519", "-out", str(key)),
                     ("pkey", "-in", str(key), "-pubout", "-outform", "DER", "-out", str(public)),
                     ("pkeyutl", "-sign", "-rawin", "-inkey", str(key), "-in", str(message), "-out", str(signature))):
            subprocess.run([executable, *args], check=True, capture_output=True, timeout=5)
        self.service.verifier = OpenSSLEd25519Verifier(executable, {approval.reviewer: public.read_bytes()[-32:]})
        signed = signature.read_bytes()
        self.assertFalse(self.service.activate(manifest, report, replace(approval, generation=2), signed, now=NOW).allowed)
        self.assertTrue(self.service.activate(manifest, report, approval, signed, now=NOW).allowed)
