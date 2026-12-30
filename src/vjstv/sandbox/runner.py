"""Execute approved fixture cases using a disposable Linux worker and an external oracle."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from hashlib import sha256
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Event
from time import monotonic

from vjstv.contracts import ContractError, opaque_id

from .snapshot import require_path, source_text

FixtureValue = bool | int | str | None


def _scalar(value: object) -> bool:
    return (value is None or type(value) is bool or (type(value) is int and abs(value) < 2**53)
            or (type(value) is str and len(value) <= 512 and (not value or value.isprintable())))


@dataclass(frozen=True, slots=True)
class FixtureCase:
    arguments: tuple[FixtureValue, ...]
    expected: FixtureValue

    def __post_init__(self) -> None:
        if (not isinstance(self.arguments, tuple) or len(self.arguments) > 8
                or not all(_scalar(value) for value in self.arguments) or not _scalar(self.expected)):
            raise ContractError("invalid fixture case")


@dataclass(frozen=True, slots=True)
class FixturePlan:
    fixture_id: str
    path: str
    function: str
    cases: tuple[FixtureCase, ...]

    def __post_init__(self) -> None:
        opaque_id(self.fixture_id, "fixture ID")
        require_path(self.path)
        if (not self.path.endswith(".py") or not isinstance(self.function, str)
                or not self.function.isascii() or not self.function.isidentifier() or len(self.function) > 96
                or not isinstance(self.cases, tuple) or not 1 <= len(self.cases) <= 16
                or not all(isinstance(case, FixtureCase) for case in self.cases)):
            raise ContractError("invalid fixture plan")
        try:
            arguments_size = len(json.dumps([case.arguments for case in self.cases], ensure_ascii=False).encode())
        except UnicodeError:
            raise ContractError("fixture inputs must be UTF-8") from None
        if arguments_size > 64 * 1024:
            raise ContractError("fixture arguments exceed byte limit")


@dataclass(frozen=True, slots=True)
class FixtureLimits:
    cpu_seconds: int = 2
    memory_mib: int = 128
    wall_seconds: float = 3.0
    output_bytes: int = 8192

    def __post_init__(self) -> None:
        if (type(self.cpu_seconds) is not int or not 1 <= self.cpu_seconds <= 10
                or type(self.memory_mib) is not int or not 64 <= self.memory_mib <= 512
                or type(self.wall_seconds) not in (int, float) or not 0.1 <= self.wall_seconds <= 30
                or type(self.output_bytes) is not int or not 128 <= self.output_bytes <= 65536):
            raise ContractError("invalid fixture resource limits")


class ExecutionStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    OUTPUT_LIMIT = "output_limit"
    RESOURCE_LIMIT = "resource_limit"
    ISOLATION_UNAVAILABLE = "isolation_unavailable"
    RUNNER_ERROR = "runner_error"
    BUSY = "busy"


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    status: ExecutionStatus
    cause: str
    isolation: str | None = None
    exit_code: int | None = None
    output_bytes: int = 0
    cases_observed: int = 0
    cases_matched: int = 0


@dataclass(slots=True)
class _Capture:
    stop: ExecutionStatus | None = None
    marker: bytes = b""
    stdout: bytearray = field(default_factory=bytearray)
    size: int = 0


def _kill_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _collect(process: subprocess.Popen, marker_fd: int, deadline: float, limit: int,
             cancel: Event | None) -> _Capture:
    captured = _Capture()
    with selectors.DefaultSelector() as selector:
        selector.register(marker_fd, selectors.EVENT_READ, "marker")
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")
        for entry in selector.get_map().values():
            os.set_blocking(entry.fd, False)
        while selector.get_map() or process.poll() is None:
            if cancel is not None and cancel.is_set():
                captured.stop = ExecutionStatus.CANCELLED
                break
            remaining = deadline - monotonic()
            if remaining <= 0:
                captured.stop = ExecutionStatus.TIMEOUT
                break
            for entry, _ in selector.select(min(0.05, remaining)):
                try:
                    count = 2 if entry.data == "marker" else min(4096, limit + 1 - captured.size)
                    chunk = os.read(entry.fd, count)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(entry.fd)
                elif entry.data == "marker":
                    captured.marker += chunk
                    # The trusted worker emits exactly one marker before closing its pipe.
                    if len(captured.marker) > 1:
                        selector.unregister(entry.fd)
                else:
                    captured.size += len(chunk)
                    if entry.data == "stdout":
                        captured.stdout.extend(chunk)
                    if captured.size > limit:
                        captured.stop = ExecutionStatus.OUTPUT_LIMIT
                        return captured
    return captured


def _judge(capture: _Capture, return_code: int, plan: FixturePlan) -> ExecutionOutcome:
    info = {"isolation": "linux_seccomp" if capture.marker == b"R" else None,
            "exit_code": return_code, "output_bytes": capture.size}
    if capture.stop is not None:
        return ExecutionOutcome(capture.stop, capture.stop.value, **info)
    if info["isolation"] is None:
        return ExecutionOutcome(ExecutionStatus.ISOLATION_UNAVAILABLE, "isolation_not_confirmed", **info)
    if return_code == -signal.SIGXCPU or (return_code == 70 and capture.stdout == b'{"error":"memory_limit"}'):
        return ExecutionOutcome(ExecutionStatus.RESOURCE_LIMIT, "fixture_resource_limit", **info)
    if return_code != 0:
        return ExecutionOutcome(ExecutionStatus.FAILED, "fixture_process_failed", **info)
    try:
        output = json.loads(capture.stdout, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return ExecutionOutcome(ExecutionStatus.FAILED, "invalid_fixture_output", **info)
    if (not isinstance(output, dict) or output.keys() != {"results"} or not isinstance(output["results"], list)
            or len(output["results"]) != len(plan.cases) or not all(_scalar(value) for value in output["results"])):
        return ExecutionOutcome(ExecutionStatus.FAILED, "invalid_fixture_output", **info)
    matches = sum(type(actual) is type(case.expected) and actual == case.expected
                  for actual, case in zip(output["results"], plan.cases, strict=True))
    passed = matches == len(plan.cases)
    return ExecutionOutcome(ExecutionStatus.PASSED if passed else ExecutionStatus.FAILED,
                            "oracle_matched" if passed else "fixture_assertion_failed",
                            cases_observed=len(plan.cases), cases_matched=matches, **info)


def _unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate fixture output field")
        result[key] = value
    return result


class FixtureRunner:
    """Owner-configured fixture registry. Workers receive neither expected results nor host secrets."""

    def __init__(self, plans: tuple[FixturePlan, ...], *, limits: FixtureLimits = FixtureLimits(),
                 scratch_parent: Path | None = None):
        if (not isinstance(plans, tuple) or not all(isinstance(plan, FixturePlan) for plan in plans)
                or len(plans) > 64 or len({plan.fixture_id for plan in plans}) != len(plans)
                or not isinstance(limits, FixtureLimits)):
            raise ContractError("invalid approved fixture registry")
        self._plans = {plan.fixture_id: plan for plan in plans}
        self._limits = limits
        self._scratch_parent = scratch_parent
        self._slot = BoundedSemaphore(1)

    def plan(self, fixture_id: str) -> FixturePlan | None:
        return self._plans.get(fixture_id)

    def execute(self, plan: FixturePlan, source: bytes, cancel: Event | None = None) -> dict:
        started = monotonic()
        scratch = None
        if self._plans.get(plan.fixture_id) != plan:
            raise ContractError("fixture plan is outside the approved registry")
        text = source_text(source)
        if cancel is not None and cancel.is_set():
            outcome = ExecutionOutcome(ExecutionStatus.CANCELLED, "cancelled")
        elif sys.platform != "linux" or os.geteuid() == 0:
            outcome = ExecutionOutcome(ExecutionStatus.ISOLATION_UNAVAILABLE, "non_root_linux_required")
        elif not self._slot.acquire(blocking=False):
            outcome = ExecutionOutcome(ExecutionStatus.BUSY, "fixture_runner_busy")
        else:
            try:
                with TemporaryDirectory(prefix="vjstv-fixture-", dir=self._scratch_parent) as name:
                    scratch = Path(name)
                    job = scratch / "job.json"
                    job.write_text(json.dumps({
                        "path": plan.path, "function": plan.function, "source": text,
                        "arguments": [case.arguments for case in plan.cases],
                        "cpu_seconds": self._limits.cpu_seconds, "memory_mib": self._limits.memory_mib,
                    }, ensure_ascii=False), encoding="utf-8")
                    job.chmod(0o400)
                    outcome = self._run(job, plan, started + self._limits.wall_seconds, cancel)
            except OSError:
                outcome = ExecutionOutcome(ExecutionStatus.RUNNER_ERROR, "runner_or_cleanup_error")
            finally:
                self._slot.release()
        cleaned_up = scratch is None or not scratch.exists()
        if not cleaned_up:
            outcome = ExecutionOutcome(ExecutionStatus.RUNNER_ERROR, "workspace_cleanup_failed")
        plan_bytes = json.dumps(asdict(plan), sort_keys=True, separators=(",", ":")).encode()
        return {**asdict(outcome), "fixture_id": plan.fixture_id, "tested_path": plan.path,
                "fixture_plan_sha256": sha256(plan_bytes).hexdigest(), "limits": asdict(self._limits),
                "cases_expected": len(plan.cases), "duration_ms": round((monotonic() - started) * 1000),
                "workspace_cleaned": cleaned_up}

    def _run(self, job: Path, plan: FixturePlan, deadline: float, cancel: Event | None) -> ExecutionOutcome:
        worker = Path(__file__).with_name("_fixture_worker.py").resolve()
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb", buffering=0) as reader, os.fdopen(write_fd, "wb", buffering=0) as writer:
            with subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", str(worker), str(job), str(writer.fileno())],
                cwd=job.parent, env={}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                close_fds=True, pass_fds=(writer.fileno(),), start_new_session=True,
            ) as process:
                writer.close()
                try:
                    capture = _collect(process, reader.fileno(), deadline, self._limits.output_bytes, cancel)
                finally:
                    if process.poll() is None:
                        _kill_group(process)
                    process.wait()
                return _judge(capture, process.returncode, plan)
