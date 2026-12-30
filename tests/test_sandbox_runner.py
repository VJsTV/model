from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Timer
import unittest
from unittest.mock import patch

from vjstv.sandbox.runner import ExecutionStatus, FixtureCase, FixtureLimits, FixturePlan, FixtureRunner
from vjstv.sandbox.snapshot import SourceFile, SourceSnapshot
from vjstv.sandbox.tools import Edit, ProposePatch, RepositoryBroker, RunFixture, Tool, ToolDenied, parse_tool_request

COMMIT = "b" * 40


class RunnerBoundaryTests(unittest.TestCase):
    def test_command_override_and_unknown_fixture_are_denied(self):
        with self.assertRaises(ValueError):
            parse_tool_request({"schema_version": "1", "tool": "run_fixture", "fixture_id": "case", "argv": ["date"]})
        request = RunFixture("unknown")
        snapshot = SourceSnapshot(COMMIT, (SourceFile("fixture.py", b"def check(): return True\n"),))
        plan = FixturePlan("case", "fixture.py", "check", (FixtureCase((), True),))
        broker = RepositoryBroker(snapshot, capabilities=frozenset({Tool.RUN_FIXTURE}), fixtures=FixtureRunner((plan,)))
        with patch("vjstv.sandbox.runner.subprocess.Popen") as launch:
            with self.assertRaises(ToolDenied):
                broker.dispatch(request)
            with self.assertRaises(ToolDenied):
                broker.dispatch(RunFixture("case", "a" * 64))
            with self.assertRaises(ToolDenied):
                RepositoryBroker(snapshot, fixtures=FixtureRunner((plan,))).dispatch(RunFixture("case"))
            launch.assert_not_called()

    def test_missing_isolation_never_falls_back_to_unrestricted_execution(self):
        plan = FixturePlan("case", "fixture.py", "check", (FixtureCase((), True),))
        runner = FixtureRunner((plan,))
        with patch("vjstv.sandbox.runner.sys.platform", "unsupported"), patch("vjstv.sandbox.runner.subprocess.Popen") as launch:
            result = runner.execute(plan, b"def check(): return True\n")
        self.assertIs(result["status"], ExecutionStatus.ISOLATION_UNAVAILABLE)
        self.assertTrue(result["workspace_cleaned"])
        self.assertEqual(result["cases_observed"], 0)
        launch.assert_not_called()


@unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "non-root Linux fixture worker required")
class LinuxFixtureTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)

    def run_source(self, source, *, limits=FixtureLimits(), cases=(FixtureCase((), True),), cancel=None):
        plan = FixturePlan("case", "fixture.py", "check", cases)
        runner = FixtureRunner((plan,), limits=limits, scratch_parent=self.scratch)
        receipt = runner.execute(plan, source.encode(), cancel)
        self.assertTrue(receipt["workspace_cleaned"])
        self.assertEqual(list(self.scratch.iterdir()), [])
        return receipt

    def test_baseline_fail_repair_pass_and_exact_receipt_binding(self):
        original = (Path(__file__).parent / "fixtures" / "sandbox_repo" / "playback.py").read_bytes()
        item = SourceFile("playback.py", original)
        snapshot = SourceSnapshot(COMMIT, (item,))
        plan = FixturePlan("playback", item.path, "is_live", (
            FixtureCase((True, False), False), FixtureCase((True, True), True),
        ))
        broker = RepositoryBroker(snapshot, capabilities=frozenset({Tool.PROPOSE, Tool.RUN_FIXTURE}),
                                  editable_paths=frozenset({item.path}), fixtures=FixtureRunner((plan,), scratch_parent=self.scratch))
        baseline = broker.dispatch(RunFixture(plan.fixture_id))
        self.assertEqual((baseline["status"], baseline["cases_matched"]), (ExecutionStatus.FAILED, 1))
        replacement = original.decode().replace("return heartbeat_fresh", "return heartbeat_fresh and frames_advanced")
        proposal = broker.dispatch(ProposePatch((Edit(item.path, item.sha256, replacement),)))
        receipt = broker.dispatch(RunFixture(plan.fixture_id, proposal["proposal_id"]))
        self.assertEqual((receipt["status"], receipt["isolation"], receipt["cases_matched"]),
                         (ExecutionStatus.PASSED, "linux_seccomp", 2))
        for key in ("source_sha", "snapshot_sha256", "proposal_id", "patch_sha256", "changed_paths"):
            self.assertEqual(receipt[key], proposal[key])
        self.assertEqual(receipt["tested_sha256"], sha256(replacement.encode()).hexdigest())
        self.assertEqual(snapshot.file(item.path).data, original)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_environment_and_host_file_access_with_benign_sentinels(self):
        sentinel = self.scratch / "outside-fixture.txt"
        sentinel.write_text("synthetic host marker")
        isolated = self.scratch / "jobs"
        isolated.mkdir()
        plan = FixturePlan("environment", "fixture.py", "check", (FixtureCase((str(sentinel),), True),))
        runner = FixtureRunner((plan,), scratch_parent=isolated)
        source = b'''import os

def check(path):
    if os.getenv("VJSTV_SYNTHETIC_SECRET") is not None:
        return False
    try:
        with open(path, "r"):
            return False
    except PermissionError:
        return True
'''
        with patch.dict(os.environ, {"VJSTV_SYNTHETIC_SECRET": "synthetic-value"}):
            receipt = runner.execute(plan, source)
        self.assertIs(receipt["status"], ExecutionStatus.PASSED)
        self.assertNotIn("synthetic-value", json.dumps(receipt))
        self.assertEqual(sentinel.read_text(), "synthetic host marker")
        self.assertEqual(list(isolated.iterdir()), [])

    def test_network_and_local_socket_creation_are_denied(self):
        source = '''import socket

def check():
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
        try:
            socket.socket(family, socket.SOCK_STREAM)
        except PermissionError:
            continue
        return False
    return True
'''
        receipt = self.run_source(source)
        self.assertIs(receipt["status"], ExecutionStatus.PASSED)
        self.assertEqual(receipt["isolation"], "linux_seccomp")

    def test_worker_cannot_start_a_child_process(self):
        source = """import os

def check():
    try:
        child = os.fork()
    except PermissionError:
        return True
    if child == 0:
        os._exit(1)
    return False
"""
        self.assertIs(self.run_source(source)["status"], ExecutionStatus.PASSED)

    def test_oversized_stdout_and_stderr_are_bounded(self):
        for fd in (1, 2):
            with self.subTest(fd=fd):
                result = self.run_source(f"import os\ndef check():\n    os.write({fd}, b'x' * 32768)\n    return True\n",
                                         limits=FixtureLimits(output_bytes=256))
                self.assertIs(result["status"], ExecutionStatus.OUTPUT_LIMIT)
                self.assertEqual(result["output_bytes"], 257)
                self.assertEqual(result["cases_observed"], 0)

    def test_timeouts_and_cancellation_reap_and_remove_workspaces(self):
        slow = "import time\ndef check():\n    time.sleep(10)\n    return True\n"
        timed = self.run_source(slow, limits=FixtureLimits(wall_seconds=0.5))
        self.assertIs(timed["status"], ExecutionStatus.TIMEOUT)
        self.assertLess(timed["exit_code"], 0)
        cancelled = Event()
        timer = Timer(0.3, cancelled.set)
        timer.start()
        try:
            receipt = self.run_source(slow, cancel=cancelled)
        finally:
            timer.cancel()
            timer.join()
        self.assertIs(receipt["status"], ExecutionStatus.CANCELLED)
        self.assertLess(receipt["exit_code"], 0)
        before_launch = self.run_source(slow, cancel=cancelled)
        self.assertIs(before_launch["status"], ExecutionStatus.CANCELLED)
        self.assertIsNone(before_launch["exit_code"])

    def test_cpu_and_memory_caps_report_resource_failures(self):
        cpu = self.run_source("def check():\n    while True:\n        pass\n",
                              limits=FixtureLimits(cpu_seconds=1, wall_seconds=4))
        self.assertIs(cpu["status"], ExecutionStatus.RESOURCE_LIMIT)
        self.assertLess(cpu["exit_code"], 0)
        memory = self.run_source("def check():\n    return bool(bytearray(256 * 1024 * 1024))\n",
                                 limits=FixtureLimits(memory_mib=96))
        self.assertIs(memory["status"], ExecutionStatus.RESOURCE_LIMIT)

    def test_failure_and_early_zero_exit_are_not_passing_evidence(self):
        invalid = self.run_source("def check(:\n    return True\n")
        self.assertIs(invalid["status"], ExecutionStatus.FAILED)
        early = self.run_source("import os\ndef check():\n    os._exit(0)\n")
        self.assertEqual((early["exit_code"], early["cause"]), (0, "invalid_fixture_output"))
        self.assertIs(early["status"], ExecutionStatus.FAILED)
