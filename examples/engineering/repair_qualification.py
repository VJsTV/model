"""Evaluate cited diagnosis and proposed repair against frozen offline cases."""

from __future__ import annotations

from argparse import ArgumentParser
import ast
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from status_demo import _checkout
from vjstv.ci.diagnostics import Run, diagnose
from vjstv.ci.impact import link_findings, plan_impact
from vjstv.ci.qualification import qualify
from vjstv.contracts import require_version
from vjstv.repo import ManifestEntry, RepositoryIndex, RepositorySnapshot
from vjstv.sandbox.runner import FixtureCase, FixturePlan, FixtureRunner
from vjstv.sandbox.tools import Edit, ReadSource, RepositoryBroker, Tool

ROOT = Path(__file__).resolve().parents[2]
HOLDOUT = ROOT / "evals/engineering/repair-holdout.v1.json"
NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)
REPO = "Fixture/website"
TARGET = "broadcast/schedule.py"
TEST_PATH = "tests/test_schedule.py"

WINDOW = ("active_at", ("when", "start", "end"), "start <= when <= end", "start <= when < end")
SEGMENT = ("intersects", ("start", "end", "other_start", "other_end"),
           "max(start, other_start) <= min(end, other_end)", "max(start, other_start) < min(end, other_end)")
SCENARIOS = {
    "window-end": (WINDOW, "assertion"),
    "segment-boundary": (SEGMENT, "assertion"),
    "segment-narrow-patch": (SEGMENT, "assertion"),
    "status-withdrawn": (WINDOW, "withdrawn"),
    "unknown-cause": (WINDOW, "unknown"),
    "observed-build": (WINDOW, "success"),
}


def read_cases():
    data = HOLDOUT.read_bytes()
    receipt = HOLDOUT.with_suffix(".sha256").read_text().strip()
    if sha256(data).hexdigest() != receipt:
        raise ValueError("engineering qualification cases changed after freeze")
    suite = json.loads(data)
    require_version(suite["schema_version"])
    keys = [row["id"] for row in suite["cases"]]
    if len(keys) != len(set(keys)) or set(keys) != SCENARIOS.keys():
        raise ValueError("qualification case roster does not match the reviewed suite")
    return receipt, suite["cases"]


def _patch(broker, anchor, policy, *, shortcut):
    name, args, before, after = policy
    excerpt = broker.dispatch(ReadSource(anchor.path))
    if (excerpt["source_sha"], excerpt["file_sha256"]) != (anchor.revision, anchor.blob_digest):
        return None
    source = excerpt["text"]
    nodes = ast.parse(source).body
    if len(nodes) != 1 or not isinstance(nodes[0], ast.FunctionDef):
        return None
    function = nodes[0]
    if function.lineno != anchor.first_line or function.name != name or tuple(
            arg.arg for arg in function.args.args
    ) != args or len(function.body) != 1 or not isinstance(function.body[0], ast.Return):
        return None
    line = function.body[0].lineno - 1
    lines = source.splitlines(keepends=True)
    if lines[line] != f"    return {before}\n":
        return None
    lines[line] = f"    return {'False' if shortcut else after}\n"
    return Edit(anchor.path, anchor.blob_digest, "".join(lines))


def _plan(case, name, key):
    return FixturePlan(f"{case['id']}-{key}", TARGET, name,
                       tuple(FixtureCase(tuple(row[:-1]), row[-1]) for row in case[key]))


def execute(case):
    key = case["id"]
    policy, fixture_status = SCENARIOS[key]
    name, args, predicate, _ = policy
    files = {TARGET: f"def {name}({', '.join(args)}):\n    return {predicate}\n",
             TEST_PATH: f"from broadcast.schedule import {name}\n\ndef test_boundary():\n    pass\n"}
    payload = (f'  File "{TARGET}", line 2, in {name}\n'
               f"FAILED {TEST_PATH}::test_boundary\nAssertionError: expected a half-open interval\n").encode()
    if fixture_status == "unknown":
        payload = b"fixture runner reported an unknown failure\n"
    elif fixture_status == "success":
        payload = b"synthetic build completed\n"
    with TemporaryDirectory(prefix="engineering-qualification-") as directory:
        _, snapshot = _checkout(Path(directory), files)
        with closing(RepositoryIndex(":memory:", REPO, current_revision=lambda: snapshot.source_sha,
                                     allowed=lambda revision, path: revision == snapshot.source_sha and path in files)) as index:
            head = RepositorySnapshot(REPO, snapshot.source_sha, tuple(
                ManifestEntry(item.path, item.sha256, len(item.data)) for item in snapshot.files))
            index.ingest(head, lambda item: snapshot.file(item.path).data)
            concluded = fixture_status == "success"
            run = Run(REPO, snapshot.source_sha, "local_fixture", key, "synthetic-quality", "verification",
                      "clean_build" if concluded else "repository_tests", "success" if concluded else "failure",
                      0 if concluded else 1, sha256(payload).hexdigest(), NOW + timedelta(days=1))
            report = diagnose(run, now=NOW, admitted=lambda _: fixture_status != "withdrawn", read_log=lambda: payload,
                              source_paths=frozenset(files), tests={TEST_PATH: frozenset({"test_boundary"})})
            links = link_findings(report, index)
            cause = report.findings[0].cause if report.findings else None
            linked = {cite.path for group in links for cite in group}
            result = {"id": key, "cause": cause, "artifact_state": report.artifact_state,
                      "diagnostic": report.to_wire(), "links": [[item.to_wire() for item in group] for group in links]}
            if cause != "test_assertion" or TARGET not in linked:
                return result | {"state": "abstained", "qualification": None}
            [anchor] = index.find(path=TARGET, symbol=name, limit=1)
            regression, holdout = (_plan(case, name, label) for label in ("regression", "independent"))
            broker = RepositoryBroker(snapshot, capabilities=frozenset({Tool.READ, Tool.PROPOSE, Tool.RUN_FIXTURE}),
                                      editable_paths=frozenset({TARGET}), fixtures=FixtureRunner((regression, holdout)))
            outcome = qualify(broker, snapshot, regression, holdout,
                              propose=lambda: _patch(broker, anchor.citation, policy, shortcut=key.endswith("narrow-patch")),
                              current=lambda: index.cite(anchor.citation.evidence_id) == anchor)
            state = ("NOT_EXECUTED" if outcome.replay and outcome.replay.before
                     and outcome.replay.before["status"] == "isolation_unavailable" else outcome.state)
            return result | {"state": state, "qualification": outcome.to_wire(),
                             "impact": plan_impact(report, index, (TARGET,)).to_wire()}


def score():
    freeze, cases = read_cases()
    observations = []
    for case in cases:
        row = execute(case)
        row["diagnosis_correct"] = row["cause"] == case["expected_cause"]
        row["decision_correct"] = row["state"] == case["expected_state"]
        observations.append(row)
    proposed = [row for row in observations if row["qualification"] is not None
                and row["qualification"]["replay"]["proposal"] is not None]
    qualified = [row for row in proposed if row["state"] == "qualified_fixture"]
    unmeasured = sum(row["state"] == "NOT_EXECUTED" for row in observations)
    return {
        "schema_version": "1", "fixture_digest": freeze, "cases": observations,
        "metrics": {"cases": len(cases), "diagnosis_decisions_correct": sum(row["diagnosis_correct"] for row in observations),
                    "patches_proposed": len(proposed), "independently_qualified": len(qualified),
                    "narrow_patches_rejected": sum(row["state"] == "holdout_regression" for row in proposed),
                    "required_abstentions": sum(row["state"] == "abstained" for row in observations),
                    "not_executed": unmeasured, "human_acceptance": "NOT_EXECUTED"},
        "eligible_for_review": all(row["diagnosis_correct"] and row["decision_correct"] for row in observations),
        "deployment": "unobserved", "playback": "unobserved",
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args()
    report = score()
    print(json.dumps(report, indent=2, sort_keys=True))
    raise SystemExit(1 if args.require_complete and not report["eligible_for_review"] else 0)
