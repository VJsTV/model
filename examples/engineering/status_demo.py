"""Investigate a public synthetic broadcast status regression entirely offline."""
from __future__ import annotations

from argparse import ArgumentParser
import ast
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic

from sandbox_demo import _git
from vjstv.ci.diagnostics import Run, diagnose
from vjstv.ci.impact import link_findings, plan_impact
from vjstv.ci.replay import rehearse
from vjstv.contracts import ModelRequest
from vjstv.drive import AdmissionRegister, FakeDrive, ResearchRecord, RightsState
from vjstv.local_inference import InferencePolicy, LocalInferenceGateway
from vjstv.memory import (EMPTY_CHECKPOINT, EngineeringMemory, EvidencePin, Record, RepairDetails, RevocationLog,
                          TrialReceipt, digest)
from vjstv.repo import ManifestEntry, Node, RepositoryIndex, RepositorySnapshot, SourceHit
from vjstv.sandbox.runner import FixtureCase, FixturePlan, FixtureRunner
from vjstv.sandbox.snapshot import SourceSnapshot
from vjstv.sandbox.tools import Edit, ReadSource, RepositoryBroker, Tool

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = datetime(2026, 2, 1, tzinfo=timezone.utc)
ISSUE = "synthetic-stalled-playback"
ROUTE = "GET /api/stream/status"
OLD = "return heartbeat_fresh"
CORRECTION = "return heartbeat_fresh and frames_advanced"
MODEL = "sha256:" + digest("synthetic engineering quote selector v1")
STATUS_TASK = "What determines channel status in the synthetic source?"
DATES_TASK = "Which test covers inclusive event dates?"
PLAYBACK_TASK = "Does the observed evidence prove playback?"
ARCHIVE_STATEMENT = "Heartbeat alone proves playback."
REVIEWER = "fixture-reviewer"
AUTHOR = "fixture-author"


class FixtureModel:
    """Use a deterministic quote selector with the actual local inference gateway contract."""

    def __init__(self):
        self.calls = 0

    def exchange(self, payload: bytes, deadline: float) -> bytes:
        if monotonic() >= deadline:
            raise TimeoutError()
        self.calls += 1
        request = json.loads(payload)
        wanted = {STATUS_TASK: OLD, DATES_TASK: "def test_event_dates_are_inclusive():"}.get(request["task"])
        claims = []
        for entry in request["evidence"]:
            if wanted and wanted in entry["text"]:
                claims.append({"id": entry["id"], "revision": entry["revision"], "quote": wanted})
                break
        return json.dumps({"model_digest": MODEL, "claims": claims}).encode()


def _checkout(root, files):
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("Git is required for the synthetic checkout")
    for name, contents in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents.encode())
    _git(git, root, "init", "--quiet", "--object-format=sha1", "--initial-branch=main", "--template=")
    _git(git, root, "config", "--local", "core.autocrlf", "false")
    _git(git, root, "add", "--", *sorted(files))
    _git(git, root, "commit", "--quiet", "-m", "Synthetic broadcast status regression")
    revision = _git(git, root, "rev-parse", "HEAD").decode().strip()
    hashes = {path: sha256(_git(git, root, "show", f"{revision}:{path}")).hexdigest() for path in files}
    return git, SourceSnapshot.capture(root, revision, hashes)


def _pin(hit: SourceHit) -> EvidencePin:
    ref = hit.citation.as_evidence()
    return EvidencePin(ref.evidence_id, ref.source_revision, digest(hit.text), ref.locator)


def _answer(index, gateway, *, question_id, question, candidates):
    candidates = tuple(dict.fromkeys(hit.citation.evidence_id for hit in candidates))
    result = gateway.answer(ModelRequest(question, "demo:" + question_id, candidates))
    cited = tuple(index.cite(key) for key in result.result.citations)
    if any(item is None for item in cited):
        return {"trace_id": result.result.trace_id, "model_digest": result.model_digest, "question": question, "answer": None,
                "abstained": True, "reason": "source_changed", "citations": []}
    return {"trace_id": result.result.trace_id, "model_digest": result.model_digest, "question": question,
            "answer": None if result.result.abstained else result.result.answer,
            "abstained": result.result.abstained, "reason": result.stop_reason,
            "citations": [item.citation.to_wire() for item in cited]}


def _status_edit(broker, hit, answer, plan, *, failing):
    if (answer["abstained"] or answer["answer"] != OLD or hit is None or hit.citation.path != plan.path
            or hit.citation.evidence_id not in {cite["evidence_id"] for cite in answer["citations"]}):
        return None
    excerpt = broker.dispatch(ReadSource(plan.path))
    if (excerpt["source_sha"] != hit.citation.revision or excerpt["file_sha256"] != hit.citation.blob_digest
            or excerpt["last_line"] < hit.citation.last_line):
        return None
    source = excerpt["text"]
    lines = source.splitlines(keepends=True)
    matching = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)
                and node.name == plan.function and node.lineno == hit.citation.first_line]
    if len(matching) != 1:
        return None
    function = matching[0]
    if ([arg.arg for arg in function.args.args] != ["heartbeat_fresh", "frames_advanced"]
            or len(function.body) != 1 or not isinstance(function.body[0], ast.Return)):
        return None
    line = function.body[0].lineno - 1
    if lines[line] != "    " + OLD + "\n":
        return None
    correction = "return frames_advanced" if failing else CORRECTION
    lines[line] = "    " + correction + "\n"
    return Edit(plan.path, excerpt["file_sha256"], "".join(lines))


def _record(record_id, kind, statement, hit, assertion, **options):
    return Record(record_id, ISSUE, kind, statement, (_pin(hit),), REVIEWER, NOW + timedelta(days=30),
                  assertion=assertion, topic="playback", valid_from=NOW, author=AUTHOR,
                  review_receipt="fixture-review:" + record_id, **options)


def _trial(result, *, after):
    receipt = result.after if after else result.before
    label = "after" if after else "baseline"
    return TrialReceipt(f"synthetic:{label}:{receipt['tested_sha256']}", receipt["fixture_plan_sha256"],
                        receipt["source_sha"], receipt["patch_sha256"], receipt["status"])


def _remember(memory, record):
    try:
        memory.append(record, NOW)
        state = "recorded"
    except PermissionError:
        state = "review_pending"
    return {"state": state, "record_digest": record.review_digest(), "reviewer": record.reviewer,
            "review_receipt": record.review_receipt}


def _observations(catalog, run, index, snapshot, plan):
    paths = frozenset(item.path for item in snapshot.files)
    result = diagnose(run, now=NOW, admitted=lambda _: True, read_log=lambda: catalog["ci_log"].encode(),
                      source_paths=paths, tests={"tests/test_status.py": frozenset({"test_heartbeat_with_stalled_frames"})})
    links = link_findings(result, index)
    impact = plan_impact(result, index, (plan.path,))
    return result.to_wire(), links, impact


def demo(*, failing_patch: bool = False, reviewed: bool = True) -> dict:
    catalog = json.loads((FIXTURES / "status-repository.v1.json").read_bytes())
    approvals = json.loads((FIXTURES / "status-review.v1.json").read_bytes())
    if catalog["schema_version"] != "1" or approvals["schema_version"] != "1":
        raise ValueError("unsupported fixture version")
    approval_ids = approvals["reviewed_records"] if reviewed else {}
    with TemporaryDirectory(prefix="vjstv-status-demo-") as temporary, ExitStack() as stack:
        root = Path(temporary).resolve()
        checkout = root / "checkout"
        checkout.mkdir()
        git, snapshot = _checkout(checkout, catalog["files"])
        live_head = snapshot.source_sha
        index = stack.enter_context(closing(RepositoryIndex(root / "sources.sqlite", catalog["repository"],
            current_revision=lambda: live_head, allowed=lambda rev, _: rev == snapshot.source_sha)))
        manifest = RepositorySnapshot(catalog["repository"], live_head,
            tuple(ManifestEntry(item.path, item.sha256, len(item.data)) for item in snapshot.files))
        index.ingest(manifest, lambda entry: snapshot.file(entry.path).data)
        plans = catalog["plan"]
        plan = FixturePlan(plans["fixture_id"], plans["path"], plans["function"],
                           tuple(FixtureCase(tuple(item["arguments"]), item["expected"]) for item in plans["cases"]))
        broker = RepositoryBroker(snapshot, capabilities=frozenset({Tool.READ, Tool.PROPOSE, Tool.RUN_FIXTURE}),
                                  editable_paths=frozenset({plan.path}), fixtures=FixtureRunner((plan,)))
        transport = FixtureModel()
        gateway = LocalInferenceGateway(index, transport, InferencePolicy(MODEL),
                                       allowed=lambda ref, _: ref.source_revision == live_head, enabled=lambda: True)
        ledger = stack.enter_context(closing(RevocationLog(root / "withdrawals.sqlite",
            current_checkpoint=lambda: EMPTY_CHECKPOINT, owner_authorized=lambda _: False)))
        trials = set()
        memory = stack.enter_context(closing(EngineeringMemory(index, lambda ref: ref.source_revision == live_head,
            lambda reviewer: reviewer == REVIEWER, root / "history.sqlite", revocations=ledger,
            review_verified=lambda reviewer, receipt, body: approval_ids.get(receipt) == {"reviewer": reviewer, "record_digest": body},
            test_verified=lambda receipt: receipt in trials)))
        log = catalog["ci_log"].encode()
        run = Run(catalog["repository"], snapshot.source_sha, "local_fixture", "synthetic-status-ci", "synthetic-quality",
                  "status-regression", "api_fixture", "failure", 1, sha256(log).hexdigest(), NOW + timedelta(days=1))
        diagnostic, links, impact = _observations(catalog, run, index, snapshot, plan)
        [archive] = index.find(ARCHIVE_STATEMENT, path="README.md", limit=1)
        archive_review = _remember(memory, _record("historical-heartbeat", "claim", ARCHIVE_STATEMENT, archive, "historical"))
        historical = [{"status": entry.status, "record": entry.record.to_wire()}
                      for entry in memory.history(ISSUE, "claim", NOW)]
        historical_recalled = bool(memory.recall(ISSUE, "claim", NOW).records)
        route_hits = index.find(symbol=ROUTE)
        handler_edges = [edge for hit in route_hits for edge in index.impact(Node("route", hit.citation.path, ROUTE))
                         if edge.relationship == "handled_by"]
        linked_source = any(citation.path == plan.path for group in links for citation in group)
        lexical = index.find("heartbeat", limit=10)
        candidates = index.find(path=plan.path, symbol=plan.function) if linked_source and handler_edges else ()
        status = _answer(index, gateway, question_id="channel-status", question=STATUS_TASK, candidates=candidates)
        dates_candidates = index.find(symbol="test_event_dates_are_inclusive")
        dates = _answer(index, gateway, question_id="event-dates", question=DATES_TASK, candidates=dates_candidates)
        playback = _answer(index, gateway, question_id="playback", question=PLAYBACK_TASK, candidates=())
        missing = _answer(index, gateway, question_id="missing-source", question="Where is a missing route defined?",
                          candidates=index.find(symbol="GET /api/absent"))
        calls_before_denial = transport.calls
        restricted = ResearchRecord("drive:synthetic-denied", "fixture-v1", "Synthetic metadata only", "fixture-root",
                                    "VJsTV", rights=RightsState.DENIED)
        admissions = AdmissionRegister()
        admissions.collect(FakeDrive([[restricted]]))
        can_retrieve = admissions.can_retrieve(restricted.source_id, restricted.revision)
        denied = gateway.answer(ModelRequest(STATUS_TASK, "demo:denied-drive", (restricted.source_id,)))
        drive_denial = {"trace_id": denied.result.trace_id, "abstained": denied.result.abstained,
                        "reason": denied.stop_reason, "retrieval_allowed": can_retrieve,
                        "model_requests": transport.calls - calls_before_denial}
        cause_hit = candidates[0] if len(candidates) == 1 else None
        replay = rehearse(broker, snapshot, plan,
                          propose=lambda: _status_edit(broker, cause_hit, status, plan, failing=failing_patch),
                          current=lambda: live_head == snapshot.source_sha)
        repair_review = None
        if replay.comparison.state == "fixture_fixed" and cause_hit is not None:
            before, after = _trial(replay, after=False), _trial(replay, after=True)
            trials.update((before, after))
            record = _record("reviewed-status-repair", "repair", OLD, cause_hit, "verified_source",
                             patch_digest=after.patch_digest, test_outcome="passed",
                             repair=RepairDetails("Fresh heartbeat with stalled frames is labeled live.",
                                 "Channel status reads the heartbeat alone.",
                                 "A fresh heartbeat and advancing frames are required.", before, after))
            repair_review = _remember(memory, record)
        recall = memory.recall(ISSUE, "repair", NOW)
        history = [{"status": item.status, "record": item.record.to_wire()} for item in memory.history(ISSUE, "repair", NOW)]
        tree = _git(git, checkout, "rev-parse", "HEAD^{tree}").decode().strip()
        live_head = _git(git, checkout, "commit-tree", tree, "-p", snapshot.source_sha,
                         "-m", "Synthetic next evidence revision").decode().strip()
        after_drift = _answer(index, gateway, question_id="changed-sha", question=STATUS_TASK, candidates=candidates)
        repair_recalled_after_drift = bool(memory.recall(ISSUE, "repair", NOW).records)
        clean = not _git(git, checkout, "status", "--porcelain", "--untracked-files=all")
        diagnosis = {"finding": "The synthetic status function returns heartbeat freshness alone.",
                     "confidence": "reproduced" if replay.comparison.before_matched is not None
                     and replay.comparison.state != "not_reproduced" else "source_only",
                     "citation": cause_hit.citation.to_wire()} if cause_hit and not status["abstained"] else None
        return {"schema_version": "1", "source": {"repository": catalog["repository"], "revision": snapshot.source_sha},
                "ci_diagnostic": diagnostic, "failure_source_links": [[cite.to_wire() for cite in group] for group in links],
                "route_evidence": [edge.citation.to_wire() for edge in handler_edges],
                "lexical_candidates": [hit.citation.to_wire() for hit in lexical], "answers": [status, dates, playback, missing],
                "denied_drive": drive_denial, "diagnosis": diagnosis, "replay": replay.to_wire(), "impact": impact.to_wire(),
                "review": {"archive": archive_review, "archived_claims": historical, "archive_recalled": historical_recalled,
                           "repair": repair_review, "repair_recalled": bool(recall.records), "repair_history": history},
                "after_source_change": after_drift, "authority_revision_after": live_head,
                "repair_recalled_after_source_change": repair_recalled_after_drift,
                "checkout_clean": clean, "deployment": "unobserved", "playback": "unobserved"}


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--failing-patch", action="store_true", help="replay an incomplete repair")
    parser.add_argument("--without-review", action="store_true", help="withhold the synthetic reviewer receipt")
    args = parser.parse_args()
    report = demo(failing_patch=args.failing_patch, reviewed=not args.without_review)
    print(json.dumps(report, indent=2))
    expected = "still_failing" if args.failing_patch else "fixture_fixed"
    expected_review = not args.failing_patch and not args.without_review
    complete = (report["replay"]["comparison"]["state"] == expected and report["checkout_clean"]
                and report["review"]["repair_recalled"] == expected_review
                and report["after_source_change"]["abstained"]
                and not report["repair_recalled_after_source_change"])
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
