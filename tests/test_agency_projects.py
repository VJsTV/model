from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import tempfile
from threading import Barrier, Thread
import unittest

from vjstv.agency.projects import (
    Milestone, Operation, ProjectConflict, ProjectDenied, ProjectJournal, ProjectPlan, Scope, Stage, Step, View,
)
from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility


NOW = datetime(2027, 2, 1, tzinfo=timezone.utc)
SCOPE = Scope("synthetic-studio", "facade")
MATERIAL = {"shortlist": "1" * 64, "availability": "2" * 64, "proposal": "3" * 64, "settlement": "4" * 64}


def proof(key, revision="fixture-v1"):
    return EvidenceRef(key, revision, "synthetic/projects", Visibility.PRIVATE, True)


def plan():
    return ProjectPlan(proof("brief"), ("artist-a", "artist-b"), "client", "reviewer", (
        Milestone("rehearsal", "rehearsal", "artist-a", NOW + timedelta(days=1), NOW + timedelta(days=2),
                  checks=("signal-test",)),
        Milestone("installation", "installation", "artist-b", NOW + timedelta(days=2), NOW + timedelta(days=3),
                  depends_on=("rehearsal",), checks=("alignment",)),
    ))


class Fixture:
    def __init__(self, path=":memory:"):
        self.revoked, self.withdrawn = set(), set()
        self.now = NOW
        self.journal = ProjectJournal(path, authorize=self.allow, evidence_current=self.current, clock=lambda: self.now)
        self.seq, self.rev = 0, 0

    def allow(self, scope, actor, revision, action):
        if scope != SCOPE or actor in self.revoked:
            return Decision.DENY
        roles = {
            Step.ARTIST_REVIEW: ("artist-a", "artist-b"), Step.CLIENT_REVIEW: ("client",),
            Step.INTERNAL_REVIEW: ("reviewer",), Step.ACCEPT: ("client",), Step.FINAL_ACCEPT: ("client",),
            Step.DECLINE: ("artist-a", "artist-b", "client", "reviewer"),
            Step.DELIVER: ("artist-a", "artist-b"), View.CLIENT_DRAFT: ("client",),
        }
        return Decision.ALLOW if actor in roles.get(action, ("manager",)) else Decision.DENY

    def current(self, scope, actor, ref):
        return scope == SCOPE and ref.evidence_id not in self.withdrawn

    def event(self, step, actor="manager", **fields):
        revision = self.rev + (step in {Step.LEAD, Step.REVISE})
        op = Operation(f"event-{self.seq + 1}", self.seq, revision, step, proof(f"record-{self.seq + 1}"), **fields)
        result = self.journal.append(SCOPE, actor, op)
        self.seq, self.rev = result.sequence, revision
        return op

    def lead(self):
        self.event(Step.LEAD)
        self.event(Step.QUALIFY, plan=plan())

    def draft(self, artifact=MATERIAL["proposal"]):
        self.event(Step.SHORTLIST, artifact=MATERIAL["shortlist"])
        self.event(Step.AVAILABILITY, artifact=MATERIAL["availability"], valid_until=NOW + timedelta(hours=12))
        self.event(Step.DRAFT, artifact=artifact)

    def review(self, artifact=MATERIAL["proposal"]):
        for step, actor in ((Step.ARTIST_REVIEW, "artist-a"), (Step.ARTIST_REVIEW, "artist-b"),
                            (Step.CLIENT_REVIEW, "client"), (Step.INTERNAL_REVIEW, "reviewer")):
            self.event(step, actor, artifact=artifact)

    def production(self, artifact=MATERIAL["proposal"]):
        self.lead()
        self.draft(artifact)
        self.review(artifact)
        self.event(Step.START, artifact=artifact)


class ProjectJournalTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.journal.close)

    def test_change_order_pins_revision_and_clears_approvals(self):
        f = self.fixture
        f.lead()
        f.draft()
        f.review()
        old_sequence = f.seq
        new_installation = replace(plan().milestones[1], due_at=NOW + timedelta(days=5))
        new = replace(plan(), brief=proof("brief", "fixture-v2"), milestones=(plan().milestones[0], new_installation))
        f.event(Step.REVISE, plan=new, target="dates-and-equipment")
        f.draft("9" * 64)
        with self.assertRaises(ProjectConflict):
            f.journal.append(SCOPE, "artist-a", Operation("late", old_sequence, 1, Step.ARTIST_REVIEW,
                                                          proof("late-approval"), artifact=MATERIAL["proposal"]))
        with self.assertRaises(ProjectConflict):
            f.event(Step.ARTIST_REVIEW, "artist-a", artifact=MATERIAL["proposal"])
        with self.assertRaises(ProjectConflict):
            f.event(Step.START, artifact="9" * 64)
        f.review("9" * 64)
        f.event(Step.START, artifact="9" * 64)
        state = f.journal.read(SCOPE, "manager")
        self.assertEqual((state.revision, state.stage, state.plan), (2, Stage.PRODUCTION, new))
        self.assertEqual(state.events[1].operation.plan.brief.source_revision, "fixture-v1")

    def test_partial_delivery_cancel_reconcile_archive_and_retry(self):
        f = self.fixture
        f.production()
        with self.assertRaises(ProjectConflict):
            f.event(Step.DELIVER, "artist-b", target="installation")
        with self.assertRaises(ProjectConflict):
            f.event(Step.DELIVER, "artist-b", target="rehearsal")
        f.event(Step.DELIVER, "artist-a", target="rehearsal")
        op = f.event(Step.ACCEPT, "client", target="rehearsal")
        self.assertEqual(f.journal.append(SCOPE, "client", op).sequence, f.seq)
        with self.assertRaises(ProjectConflict):
            f.event(Step.ACCEPT, "client", target="rehearsal")
        with self.assertRaises(ProjectConflict):
            f.event(Step.FINAL_ACCEPT, "client")
        changed = replace(plan(), milestones=(replace(plan().milestones[0], checks=("new-check",)),
                                              plan().milestones[1]))
        with self.assertRaises(ProjectConflict):
            f.event(Step.REVISE, plan=changed, target="change-accepted-work")
        f.event(Step.CANCEL, target="site-closed")
        f.event(Step.RECONCILE, artifact=MATERIAL["settlement"])
        f.event(Step.ARCHIVE)
        state = f.journal.read(SCOPE, "manager")
        self.assertEqual(state.stage, Stage.ARCHIVED)
        self.assertEqual(tuple(state.accepted), ("rehearsal",))
        self.assertEqual(state.cancelled.operation.target, "site-closed")
        self.assertEqual(len(state.events), f.seq)

    def test_full_acceptance_and_tenant_access(self):
        f = self.fixture
        f.production()
        for item, owner in (("rehearsal", "artist-a"), ("installation", "artist-b")):
            f.event(Step.DELIVER, owner, target=item)
            f.event(Step.ACCEPT, "client", target=item)
        f.event(Step.FINAL_ACCEPT, "client")
        self.assertEqual(f.journal.read(SCOPE, "manager").stage, Stage.ACCEPTED)
        with self.assertRaises(ProjectDenied):
            f.journal.read(Scope("other-tenant", SCOPE.project), "manager")
        read_queries = []
        f.journal.db.set_trace_callback(read_queries.append)
        try:
            with self.assertRaises(ProjectDenied):
                f.journal.read(SCOPE, "client")
        finally:
            f.journal.db.set_trace_callback(None)
        self.assertTrue(read_queries)
        self.assertTrue(all("body" not in query for query in read_queries))
        f.withdrawn.add("brief")
        with self.assertRaises(ProjectDenied):
            f.journal.read(SCOPE, "manager")

    def test_decline_expiry_and_revocation_block_production(self):
        f = self.fixture
        f.lead()
        f.draft()
        f.review()
        f.revoked.add("artist-a")
        with self.assertRaises(ProjectDenied):
            f.event(Step.START, artifact=MATERIAL["proposal"])
        f.revoked.clear()
        f.now = NOW + timedelta(days=1)
        with self.assertRaises(ProjectConflict):
            f.event(Step.START, artifact=MATERIAL["proposal"])
        f.now = NOW
        f.event(Step.REVISE, plan=plan(), target="reopen")
        f.draft()
        f.event(Step.DECLINE, "artist-a", artifact=MATERIAL["proposal"])
        with self.assertRaises(ProjectConflict):
            f.event(Step.ARTIST_REVIEW, "artist-a", artifact=MATERIAL["proposal"])
        with self.assertRaises(ProjectConflict):
            f.event(Step.START, artifact=MATERIAL["proposal"])

    def test_schema_version_invalid_dependencies_and_operation_replay(self):
        f = self.fixture
        op = f.event(Step.LEAD)
        self.assertEqual(Operation.parse(op.to_wire()), op)
        with self.assertRaises(ContractError):
            Operation.parse({**op.to_wire(), "schema_version": "2"})
        with self.assertRaises(ProjectConflict):
            f.journal.append(SCOPE, "manager", replace(op, evidence=proof("different")))
        with self.assertRaises(ContractError):
            replace(plan(), milestones=tuple(reversed(plan().milestones)))
        with self.assertRaises(ContractError):
            replace(plan(), artists=("client",))

    def test_versioned_fixture_replays_exactly(self):
        path = Path(__file__).with_name("fixtures") / "agency" / "project-journal.v1.json"
        body = json.loads(path.read_text())
        scope = Scope(**body["scope"])
        f = self.fixture
        for row in body["events"]:
            f.now = datetime.fromisoformat(row["recorded_at"])
            receipt = f.journal.append(scope, row["actor"], Operation.parse(row["operation"]))
            self.assertEqual(receipt.to_wire(), row)
        state = f.journal.read(scope, "manager")
        self.assertEqual({"stage": state.stage.value, "revision": state.revision,
                          "accepted": list(state.accepted), "cancellation_reason": state.cancelled.operation.target},
                         body["expected"])

    def test_persistent_replay_and_concurrent_compare_and_set(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "projects.sqlite3"
            f = Fixture(path)
            f.event(Step.LEAD)
            f.journal.close()
            barrier = Barrier(2)
            result = []

            def append(label):
                other = Fixture(path)
                try:
                    barrier.wait(timeout=5)
                    op = Operation(label, 1, 1, Step.QUALIFY, proof(label), plan=plan())
                    result.append(other.journal.append(SCOPE, "manager", op).sequence)
                except ProjectConflict:
                    result.append("conflict")
                finally:
                    other.journal.close()

            threads = [Thread(target=append, args=(label,)) for label in ("one", "two")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
            self.assertCountEqual(result, [2, "conflict"])
            reopened = Fixture(path)
            try:
                self.assertEqual(reopened.journal.read(SCOPE, "manager").stage, Stage.QUALIFIED)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            finally:
                reopened.journal.close()
