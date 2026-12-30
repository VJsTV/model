"""Compare regression receipts from the approved, read-only sandbox broker."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from threading import Event

from ..sandbox.runner import FixturePlan
from ..sandbox.snapshot import SourceSnapshot
from ..sandbox.tools import Edit, ProposePatch, RepositoryBroker, RunFixture


def _digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Comparison:
    state: str
    expected_cases: int
    before_matched: int | None = None
    after_matched: int | None = None


@dataclass(frozen=True, slots=True)
class Replay:
    comparison: Comparison
    before: dict | None = None
    proposal: dict | None = None
    after: dict | None = None

    def to_wire(self) -> dict:
        return {"schema_version": "1", "comparison": asdict(self.comparison), "before": self.before,
                "proposal": self.proposal, "after": self.after}


def _receipt(receipt: Mapping, snapshot: SourceSnapshot, plan: FixturePlan) -> bool:
    plan_hash = _digest(json.dumps(asdict(plan), sort_keys=True, separators=(",", ":")))
    return (receipt.get("schema_version") == "1" and receipt.get("source_sha") == snapshot.source_sha
            and receipt.get("snapshot_sha256") == snapshot.sha256 and receipt.get("fixture_id") == plan.fixture_id
            and receipt.get("tested_path") == plan.path and receipt.get("fixture_plan_sha256") == plan_hash
            and type(receipt.get("cases_expected")) is int and receipt["cases_expected"] == len(plan.cases))


def _observed(receipt, total):
    return (receipt.get("isolation") == "linux_seccomp" and receipt.get("workspace_cleaned") is True
            and type(receipt.get("exit_code")) is int and receipt["exit_code"] == 0
            and type(receipt.get("cases_observed")) is int
            and receipt["cases_observed"] == total and type(receipt.get("cases_matched")) is int
            and 0 <= receipt["cases_matched"] <= total)


def _baseline(receipt, snapshot, plan) -> Comparison:
    total = len(plan.cases)
    source = snapshot.file(plan.path)
    if (source is None or not _receipt(receipt, snapshot, plan) or receipt.get("proposal_id") is not None
            or receipt.get("patch_sha256") is not None or receipt.get("changed_paths") != []
            or receipt.get("tested_sha256") != source.sha256):
        return Comparison("invalid_receipt", total)
    if not _observed(receipt, total):
        return Comparison("baseline_unavailable", total)
    matched = receipt["cases_matched"]
    if receipt.get("status") == "failed" and receipt.get("cause") == "fixture_assertion_failed" and matched < total:
        return Comparison("reproduced", total, matched)
    if receipt.get("status") == "passed" and receipt.get("cause") == "oracle_matched" and matched == total:
        return Comparison("not_reproduced", total, matched)
    return Comparison("invalid_receipt", total)


def compare(snapshot: SourceSnapshot, plan: FixturePlan, edit: Edit, before: Mapping,
            proposal: Mapping, after: Mapping) -> Comparison:
    """Check exact source, fixture, patch and observed assertions before crediting a repair."""
    baseline = _baseline(before, snapshot, plan)
    if baseline.state != "reproduced":
        return baseline
    total = baseline.expected_cases
    diff = proposal.get("diff")
    patch_sha = _digest(diff) if isinstance(diff, str) else None
    proposal_id = _digest(f"{snapshot.sha256}:{patch_sha}") if patch_sha is not None else None
    if (edit.path != plan.path or edit.expected_sha256 != before["tested_sha256"]
            or proposal.get("schema_version") != "1" or proposal.get("source_sha") != snapshot.source_sha
            or proposal.get("snapshot_sha256") != snapshot.sha256 or proposal.get("changed_paths") != [edit.path]
            or not patch_sha or proposal.get("patch_sha256") != patch_sha or proposal.get("proposal_id") != proposal_id
            or not _receipt(after, snapshot, plan) or after.get("limits") != before.get("limits")
            or after.get("proposal_id") != proposal_id or after.get("patch_sha256") != patch_sha
            or after.get("changed_paths") != [edit.path] or after.get("tested_sha256") != _digest(edit.replacement)):
        return Comparison("invalid_receipt", total)
    if not _observed(after, total):
        return Comparison("patched_unavailable", total, baseline.before_matched)
    matched = after["cases_matched"]
    if after.get("status") == "passed" and after.get("cause") == "oracle_matched" and matched == total:
        return Comparison("fixture_fixed", total, baseline.before_matched, matched)
    if after.get("status") == "failed" and after.get("cause") == "fixture_assertion_failed" and matched < total:
        return Comparison("still_failing", total, baseline.before_matched, matched)
    return Comparison("invalid_receipt", total)


def rehearse(broker: RepositoryBroker, snapshot: SourceSnapshot, plan: FixturePlan, *,
              propose: Callable[[], Edit | None], current: Callable[[], bool], cancel: Event | None = None) -> Replay:
    """Reproduce first, then request an authorized edit and re-run the identical plan."""
    def available():
        return current() is True and (cancel is None or not cancel.is_set())

    if not available():
        return Replay(Comparison("unavailable", len(plan.cases)))
    before = broker.dispatch(RunFixture(plan.fixture_id), cancel=cancel)
    if not available():
        return Replay(Comparison("unavailable", len(plan.cases)))
    baseline = _baseline(before, snapshot, plan)
    if baseline.state != "reproduced":
        return Replay(baseline, before)
    edit = propose()
    if not available():
        return Replay(Comparison("unavailable", len(plan.cases)))
    if edit is None:
        return Replay(baseline, before)
    if edit.path != plan.path:
        raise ValueError("fixture edit must target the registered source file")
    proposal = broker.dispatch(ProposePatch((edit,)))
    if not available():
        return Replay(Comparison("unavailable", len(plan.cases)))
    after = broker.dispatch(RunFixture(plan.fixture_id, proposal["proposal_id"]), cancel=cancel)
    if not available():
        return Replay(Comparison("unavailable", len(plan.cases)))
    comparison = compare(snapshot, plan, edit, before, proposal, after)
    return Replay(comparison, before, proposal, after) if comparison.state != "invalid_receipt" else Replay(comparison)
