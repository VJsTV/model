from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from vjstv.ci.diagnostics import Run, diagnose
from vjstv.ci.impact import link_findings, plan_impact
from vjstv.ci.replay import compare, rehearse
from vjstv.repo import ManifestEntry, RepositoryIndex, RepositorySnapshot
from vjstv.sandbox.runner import FixtureCase, FixturePlan, FixtureRunner
from vjstv.sandbox.snapshot import SourceFile, SourceSnapshot
from vjstv.sandbox.tools import Edit, RepositoryBroker, Tool

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SHA = "a" * 40


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.head = SHA
        self.files = {"_includes/card.liquid": b"{% if fixture %}\n", "api/status.py": b"def status():\n    return False\n",
                      "tests/test_status.py": b"from api.status import status\n\ndef test_status():\n    assert status()\n",
                      "tests/check_focus.py": b"def check():\n    return True\n"}
        self.index = RepositoryIndex(":memory:", "Fixture/website", current_revision=lambda: self.head,
                                     allowed=lambda *_: True)
        self.addCleanup(self.index.close)
        entries = tuple(ManifestEntry(path, sha256(body).hexdigest(), len(body)) for path, body in self.files.items())
        self.index.ingest(RepositorySnapshot("Fixture/website", SHA, entries), lambda item: self.files[item.path])

    def run_for(self, payload, check="repository_tests"):
        return Run("Fixture/website", SHA, "local_fixture", "replay-1", "fixture-quality", "test",
                   check, "failure", 1, sha256(payload).hexdigest(), NOW + timedelta(days=1))

    def analyze(self, payload, check="repository_tests"):
        return diagnose(self.run_for(payload, check), now=NOW, admitted=lambda _: True, read_log=lambda: payload,
                        source_paths=frozenset(self.files), tests={"tests/test_status.py": frozenset({"test_status"})})

    def test_synthetic_ci_classifications_and_version(self):
        fixture = json.loads((FIXTURES / "ci_diagnostics_v1.json").read_bytes())
        for vector in fixture["log_cases"]:
            with self.subTest(check=vector["check"], cause=vector["cause"]):
                result = self.analyze(vector["log"].encode(), vector["check"])
                self.assertEqual(result.findings[0].cause, vector["cause"])
                self.assertEqual(result.artifact_state, "verified_digest")
                self.assertEqual(result.to_wire()["deployment"], "unobserved")
                self.assertEqual(result.to_wire()["playback"], "unobserved")
                self.assertEqual(Run.parse(result.run.to_wire()), result.run)
        with self.assertRaises(ValueError):
            Run.parse({**result.run.to_wire(), "schema_version": "2"})

    def test_read_requires_a_current_pinned_artifact(self):
        payload = b"AssertionError: expected fixture"
        run = self.run_for(payload)
        reader = Mock(return_value=payload)
        for item, clock, admission, state in (
                (run, NOW, False, "withdrawn"), (run, run.expires_at, True, "expired"),
                (replace(run, log_digest=None, expires_at=None), NOW, True, "missing")):
            result = diagnose(item, now=clock, admitted=lambda _: admission, read_log=reader)
            self.assertEqual((result.artifact_state, result.findings), (state, ()))
        reader.assert_not_called()
        for candidate, state in ((None, "missing"), (b"different", "digest_mismatch"), (b"x" * (262144 + 1), "invalid")):
            result = diagnose(run, now=NOW, admitted=lambda _: True, read_log=lambda: candidate)
            self.assertEqual(result.artifact_state, state)
        decision = Mock(side_effect=(True, False))
        withdrawn = diagnose(run, now=NOW, admitted=decision, read_log=reader)
        self.assertEqual((withdrawn.artifact_state, withdrawn.findings), ("withdrawn", ()))

    def test_secrets_and_log_conclusions_are_outside_outputs(self):
        payload = (b"\x1b[31mAssertionError: expected fixture\x1b[0m\n::error file=private/hidden.py,line=5::API fixture failed\n"
                   b"token=synthetic-secret-material\nPASSED locally\n"
                   b'  File "/home/privateperson/customer/file.py", line 18\n'
                   b"FAILED tests/test_status.py::unapproved_person_name\n")
        result = self.analyze(payload)
        report = json.dumps(result.to_wire())
        for text in ("synthetic-secret-material", "private/hidden.py", "privateperson", "unapproved_person_name", "PASSED"):
            self.assertNotIn(text, report)
        self.assertEqual(result.run.conclusion, "failure")
        bad = replace(result.run, conclusion="success")
        self.assertEqual(diagnose(bad, now=NOW, admitted=lambda _: True, read_log=lambda: payload).artifact_state,
                         "inconsistent")

    def test_citations_and_regression_impact_require_the_run_commit(self):
        result = self.analyze(b'  File "api/status.py", line 2, in status\nAssertionError: expected state\n'
                              b'FAILED tests/test_status.py::test_status\n')
        self.assertEqual({cite.path for group in link_findings(result, self.index) for cite in group},
                         {"api/status.py", "tests/test_status.py"})
        plan = plan_impact(result, self.index, ("api/status.py",))
        self.assertEqual(plan.affected_tests, ("tests/test_status.py",))
        self.assertEqual(plan.checks, ("repository_tests", "api_fixture"))
        self.assertTrue(all(item["state"] == "not_run" for item in plan.to_wire()["checks"]))
        self.assertIn("clean_build", plan_impact(result, self.index, ("some-new/file.py",)).checks)
        self.head = "b" * 40
        self.assertFalse(any(link_findings(result, self.index)))
        self.assertEqual(plan_impact(result, self.index, ("api/status.py",)).state, "stale_source")


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.path = "playback.py"
        source = (FIXTURES / "sandbox_repo" / self.path).read_bytes()
        self.snapshot = SourceSnapshot(SHA, (SourceFile(self.path, source),))
        self.plan = FixturePlan("ci-synthetic", self.path, "is_live", (
            FixtureCase((True, False), False), FixtureCase((True, True), True), FixtureCase((False, True), False),
        ))
        self.broker = RepositoryBroker(self.snapshot, capabilities=frozenset({Tool.PROPOSE, Tool.RUN_FIXTURE}),
                                       editable_paths=frozenset({self.path}), fixtures=FixtureRunner((self.plan,)))
        self.edit = Edit(self.path, sha256(source).hexdigest(),
                         source.decode().replace("return heartbeat_fresh", "return heartbeat_fresh and frames_advanced"))

    def test_baseline_and_patch_are_compared_on_the_same_registered_oracle(self):
        result = rehearse(self.broker, self.snapshot, self.plan, propose=lambda: self.edit, current=lambda: True)
        if result.comparison.state == "baseline_unavailable" and result.before["status"] == "isolation_unavailable":
            self.skipTest("isolated fixture runner unavailable")
        self.assertEqual((result.comparison.state, result.comparison.before_matched, result.comparison.after_matched),
                         ("fixture_fixed", 2, 3))
        for update in ({"source_sha": "1" * 40}, {"fixture_plan_sha256": "0" * 64}, {"tested_sha256": "0" * 64},
                       {"patch_sha256": "0" * 64}, {"cases_matched": 2}, {"limits": {}}):
            forged = compare(self.snapshot, self.plan, self.edit, result.before, result.proposal,
                             {**result.after, **update})
            self.assertEqual(forged.state, "invalid_receipt")
        unsafe = compare(self.snapshot, self.plan, self.edit, result.before, result.proposal,
                         {**result.after, "isolation": None})
        self.assertEqual(unsafe.state, "patched_unavailable")
        self.assertEqual(self.snapshot.file(self.path).data, (FIXTURES / "sandbox_repo" / self.path).read_bytes())

    def test_withdrawal_prevents_dispatch_or_retention(self):
        broker = Mock()
        result = rehearse(broker, self.snapshot, self.plan, propose=lambda: self.edit, current=lambda: False)
        self.assertEqual(result.comparison.state, "unavailable")
        broker.dispatch.assert_not_called()
