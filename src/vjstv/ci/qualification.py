"""Qualify a review-only repair on a separate, pre-registered regression plan."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
from threading import Event

from ..sandbox.runner import FixturePlan
from ..sandbox.snapshot import SourceSnapshot
from ..sandbox.tools import Edit, RepositoryBroker, RunFixture, ToolDenied
from .replay import Replay, _observed, _receipt, rehearse


@dataclass(frozen=True, slots=True)
class Qualification:
    state: str
    replay: Replay | None = None
    holdout: dict | None = None

    def to_wire(self) -> dict:
        return {"schema_version": "1", "state": self.state,
                "replay": self.replay.to_wire() if self.replay else None, "holdout": self.holdout}


def _inputs(plan: FixturePlan) -> set[str]:
    return {json.dumps(case.arguments, ensure_ascii=True) for case in plan.cases}


def qualify(broker: RepositoryBroker, snapshot: SourceSnapshot, regression: FixturePlan, holdout: FixturePlan, *,
            propose: Callable[[], Edit | None], current: Callable[[], bool],
            cancel: Event | None = None) -> Qualification:
    """Reproduce and repair first, then test the exact patch against separate inputs."""
    if (regression.fixture_id == holdout.fixture_id
            or (regression.path, regression.function) != (holdout.path, holdout.function)
            or _inputs(regression) & _inputs(holdout)):
        raise ValueError("the holdout requires separate inputs for the exact regression target")

    def available():
        try:
            return current() is True and (cancel is None or not cancel.is_set())
        except Exception:
            return False

    repair = rehearse(broker, snapshot, regression, propose=propose, current=available, cancel=cancel)
    if repair.comparison.state != "fixture_fixed":
        return Qualification(repair.comparison.state, repair if available() else None)
    if not available():
        return Qualification("unavailable")
    baseline = repair.after
    try:
        receipt = broker.dispatch(RunFixture(holdout.fixture_id, repair.proposal["proposal_id"]), cancel=cancel)
    except ToolDenied:
        return Qualification("holdout_unavailable", repair) if available() else Qualification("unavailable")
    if not available():
        return Qualification("unavailable")
    total = len(holdout.cases)
    bound = ("changed_paths", "limits", "patch_sha256", "proposal_id", "tested_sha256")
    if (not isinstance(receipt, Mapping) or not _receipt(receipt, snapshot, holdout)
            or any(receipt.get(key) != baseline[key] for key in bound)):
        return Qualification("holdout_invalid", repair)
    if not _observed(receipt, total):
        return Qualification("holdout_unavailable", repair, receipt)
    if (receipt["status"], receipt["cause"], receipt["cases_matched"]) == ("passed", "oracle_matched", total):
        return Qualification("qualified_fixture", repair, receipt)
    if (receipt["status"] == "failed" and receipt["cause"] == "fixture_assertion_failed"
            and receipt["cases_matched"] < total):
        return Qualification("holdout_regression", repair, receipt)
    return Qualification("holdout_invalid", repair)
