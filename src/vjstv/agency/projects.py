"""Private project journal. All decisions are local review records."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from ..contracts import ContractError, Decision, EvidenceRef, VERSION, _wire_object, opaque_id, require_version
from ..rights import require_instant


class Step(StrEnum):
    LEAD = "lead"
    QUALIFY = "qualify"
    SHORTLIST = "shortlist"
    AVAILABILITY = "availability"
    DRAFT = "draft"
    ARTIST_REVIEW = "artist_review"
    CLIENT_REVIEW = "client_review"
    DECLINE = "decline"
    INTERNAL_REVIEW = "internal_review"
    START = "start"
    DELIVER = "deliver"
    ACCEPT = "accept"
    FINAL_ACCEPT = "final_accept"
    CANCEL = "cancel"
    REVISE = "revise"
    RECONCILE = "reconcile"
    ARCHIVE = "archive"


class Stage(StrEnum):
    LEAD = "lead"
    QUALIFIED = "qualified"
    SHORTLISTED = "shortlisted"
    AVAILABLE = "available"
    REVIEW = "review"
    PRODUCTION = "production"
    ACCEPTED = "accepted"
    CANCELLED = "cancelled"
    RECONCILED = "reconciled"
    ARCHIVED = "archived"


class View(StrEnum):
    MANAGER = "manager"
    CLIENT_DRAFT = "client_draft"


class ProjectConflict(ContractError):
    """The operation requires the current sequence or a different transition."""


class ProjectDenied(PermissionError):
    def __init__(self):
        super().__init__("project access or evidence is unavailable")


def _stamp(value):
    require_instant(value)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _time(value):
    try:
        result = datetime.fromisoformat(value)
        require_instant(result)
        return result
    except (TypeError, ValueError):
        raise ContractError("invalid project time") from None


def _ids(values, limit=64):
    if not isinstance(values, tuple) or len(values) > limit:
        raise ContractError("invalid project identifiers")
    for value in values:
        opaque_id(value, "project identifier")
    if len(set(values)) != len(values):
        raise ContractError("duplicate project identifiers")


def _items(raw, parser):
    if not isinstance(raw, list) or len(raw) > 64:
        raise ContractError("invalid project list")
    return tuple(parser(item) for item in raw)


def _digest(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ContractError("a project artifact requires a SHA-256 digest")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


@dataclass(frozen=True, slots=True)
class Milestone:
    id: str
    responsibility: str
    owner: str
    starts_at: datetime
    due_at: datetime
    depends_on: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()

    def __post_init__(self):
        for value in (self.id, self.responsibility, self.owner):
            opaque_id(value, "milestone identifier")
        if _stamp(self.starts_at) >= _stamp(self.due_at):
            raise ContractError("milestone must finish after it starts")
        _ids(self.depends_on)
        _ids(self.checks)

    def to_wire(self):
        return {**asdict(self), "starts_at": _stamp(self.starts_at), "due_at": _stamp(self.due_at),
                "depends_on": list(self.depends_on), "checks": list(self.checks)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(raw["id"], raw["responsibility"], raw["owner"], _time(raw["starts_at"]),
                   _time(raw["due_at"]), _items(raw["depends_on"], lambda item: item),
                   _items(raw["checks"], lambda item: item))


@dataclass(frozen=True, slots=True)
class ProjectPlan:
    brief: EvidenceRef
    artists: tuple[str, ...]
    client_reviewer: str
    independent_reviewer: str
    milestones: tuple[Milestone, ...]

    def __post_init__(self):
        if not isinstance(self.brief, EvidenceRef) or not self.brief.reviewed:
            raise ContractError("a plan needs reviewed brief evidence")
        _ids(self.artists, 16)
        _ids((*self.artists, self.client_reviewer, self.independent_reviewer), 18)
        if not self.artists or not isinstance(self.milestones, tuple) or not 1 <= len(self.milestones) <= 64:
            raise ContractError("a plan needs talent and milestones")
        completed = {}
        for item in self.milestones:
            if not isinstance(item, Milestone) or item.id in completed:
                raise ContractError("invalid or duplicate milestone")
            if any(key not in completed or _stamp(completed[key]) > _stamp(item.starts_at)
                   for key in item.depends_on):
                raise ContractError("dependencies must precede the milestone and finish before it starts")
            completed[item.id] = item.due_at

    def to_wire(self):
        return {"brief": asdict(self.brief), "artists": list(self.artists),
                "client_reviewer": self.client_reviewer, "independent_reviewer": self.independent_reviewer,
                "milestones": [item.to_wire() for item in self.milestones]}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(EvidenceRef.parse(raw["brief"]), _items(raw["artists"], lambda item: item),
                   raw["client_reviewer"], raw["independent_reviewer"], _items(raw["milestones"], Milestone.parse))


_PLAN_STEPS = {Step.QUALIFY, Step.REVISE}
_ARTIFACT_STEPS = {Step.SHORTLIST, Step.AVAILABILITY, Step.DRAFT, Step.ARTIST_REVIEW, Step.CLIENT_REVIEW,
                   Step.INTERNAL_REVIEW, Step.DECLINE, Step.START, Step.RECONCILE}
_TARGET_STEPS = {Step.DELIVER, Step.ACCEPT, Step.CANCEL, Step.REVISE}
_REVIEWS = {Step.ARTIST_REVIEW, Step.CLIENT_REVIEW, Step.INTERNAL_REVIEW, Step.DECLINE}
_TRANSITIONS = {
    Step.QUALIFY: (Stage.LEAD, Stage.QUALIFIED),
    Step.SHORTLIST: (Stage.QUALIFIED, Stage.SHORTLISTED),
    Step.AVAILABILITY: (Stage.SHORTLISTED, Stage.AVAILABLE),
    Step.DRAFT: (Stage.AVAILABLE, Stage.REVIEW),
    Step.START: (Stage.REVIEW, Stage.PRODUCTION),
    Step.FINAL_ACCEPT: (Stage.PRODUCTION, Stage.ACCEPTED),
    Step.ARCHIVE: (Stage.RECONCILED, Stage.ARCHIVED),
}


@dataclass(frozen=True, slots=True)
class Operation:
    id: str
    expected_sequence: int
    revision: int
    step: Step
    evidence: EvidenceRef
    plan: ProjectPlan | None = None
    artifact: str | None = None
    target: str | None = None
    valid_until: datetime | None = None

    def __post_init__(self):
        opaque_id(self.id, "project operation")
        if (type(self.expected_sequence) is not int or not 0 <= self.expected_sequence < 10**6
                or type(self.revision) is not int or not 1 <= self.revision < 10**6
                or not isinstance(self.step, Step) or not isinstance(self.evidence, EvidenceRef)
                or not self.evidence.reviewed):
            raise ContractError("invalid project operation")
        for value, expected, name in (
            (self.plan, self.step in _PLAN_STEPS, "plan"),
            (self.artifact, self.step in _ARTIFACT_STEPS, "artifact"),
            (self.target, self.step in _TARGET_STEPS, "target"),
            (self.valid_until, self.step is Step.AVAILABILITY, "expiry"),
        ):
            if (value is not None) != expected:
                raise ContractError(f"invalid project operation {name}")
        if self.plan is not None and not isinstance(self.plan, ProjectPlan):
            raise ContractError("invalid project plan")
        if self.artifact is not None:
            _digest(self.artifact)
        if self.target is not None:
            opaque_id(self.target, "project operation target")
        if self.valid_until is not None:
            require_instant(self.valid_until)

    def to_wire(self):
        result = {"schema_version": VERSION, "id": self.id, "expected_sequence": self.expected_sequence,
                  "revision": self.revision, "step": self.step.value, "evidence": asdict(self.evidence)}
        if self.plan is not None:
            result["plan"] = self.plan.to_wire()
        if self.artifact is not None:
            result["artifact"] = self.artifact
        if self.target is not None:
            result["target"] = self.target
        if self.valid_until is not None:
            result["valid_until"] = _stamp(self.valid_until)
        return result

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", "id", "expected_sequence", "revision", "step", "evidence"},
                     {"plan", "artifact", "target", "valid_until"})
        require_version(raw["schema_version"])
        if any(name in raw and raw[name] is None for name in ("plan", "artifact", "target", "valid_until")):
            raise ContractError("omit inapplicable project operation fields")
        try:
            step = Step(raw["step"])
        except (ValueError, TypeError):
            raise ContractError("unknown project step") from None
        return cls(raw["id"], raw["expected_sequence"], raw["revision"], step, EvidenceRef.parse(raw["evidence"]),
                   ProjectPlan.parse(raw["plan"]) if "plan" in raw else None,
                   raw.get("artifact"), raw.get("target"), _time(raw["valid_until"]) if "valid_until" in raw else None)


@dataclass(frozen=True, slots=True)
class Scope:
    tenant: str
    project: str

    def __post_init__(self):
        opaque_id(self.tenant, "tenant")
        opaque_id(self.project, "project")


@dataclass(frozen=True, slots=True)
class Event:
    actor: str
    at: datetime
    operation: Operation

    @property
    def sequence(self):
        return self.operation.expected_sequence + 1

    def to_wire(self):
        return {"schema_version": VERSION, "sequence": self.sequence, "actor": self.actor,
                "recorded_at": _stamp(self.at), "operation": self.operation.to_wire()}


@dataclass(slots=True)
class ProjectState:
    scope: Scope
    stage: Stage | None = None
    revision: int = 0
    events: list[Event] = field(default_factory=list)
    plan: ProjectPlan | None = None
    lead: Event | None = None
    plan_event: Event | None = None
    shortlist: Event | None = None
    availability: Event | None = None
    draft: Event | None = None
    reviews: dict[str, Event] = field(default_factory=dict)
    delivered: dict[str, Event] = field(default_factory=dict)
    accepted: dict[str, tuple[Event, Event]] = field(default_factory=dict)
    committed_draft: Event | None = None
    cancelled: Event | None = None

    def prerequisites(self):
        return tuple(event for event in (self.lead, self.plan_event, self.shortlist, self.availability, self.draft)
                     if event is not None)

    def review_actor(self, step, actor):
        if step is Step.ARTIST_REVIEW:
            return actor in self.plan.artists
        if step is Step.CLIENT_REVIEW:
            return actor == self.plan.client_reviewer
        if step is Step.INTERNAL_REVIEW:
            return actor == self.plan.independent_reviewer
        return actor in (*self.plan.artists, self.plan.client_reviewer, self.plan.independent_reviewer)

    def _plan(self, event):
        new = event.operation.plan
        if event.actor in (*new.artists, new.client_reviewer, new.independent_reviewer):
            raise ProjectConflict("the plan author cannot review the same proposal")
        if self.plan is not None:
            old_items = {item.id: item for item in self.plan.milestones}
            new_items = {item.id: item for item in new.milestones}
            if any(old_items[key] != new_items.get(key) for key in self.accepted):
                raise ProjectConflict("a change order cannot alter accepted milestones")
        self.plan, self.plan_event = new, event

    def add(self, event):
        op = event.operation
        expected_revision = self.revision + (op.step in {Step.LEAD, Step.REVISE})
        if (op.expected_sequence != len(self.events) or op.revision != expected_revision
                or self.events and event.at < self.events[-1].at):
            raise ProjectConflict("project sequence, revision or time is stale")
        if op.step in _TRANSITIONS and self.stage is not _TRANSITIONS[op.step][0]:
            raise ProjectConflict("project prerequisites are incomplete")
        if op.step is Step.LEAD:
            if self.stage is not None:
                raise ProjectConflict("project already opened")
            self.lead, self.stage = event, Stage.LEAD
        elif op.step is Step.QUALIFY:
            self._plan(event)
        elif op.step is Step.REVISE:
            if self.stage not in {Stage.QUALIFIED, Stage.SHORTLISTED, Stage.AVAILABLE, Stage.REVIEW, Stage.PRODUCTION}:
                raise ProjectConflict("cannot revise this project stage")
            self._plan(event)
            self.stage = Stage.QUALIFIED
            self.shortlist = self.availability = self.draft = None
            self.reviews.clear()
            self.delivered = {key: delivery for key, delivery in self.delivered.items() if key in self.accepted}
        elif op.step is Step.SHORTLIST:
            self.shortlist = event
        elif op.step is Step.AVAILABILITY:
            if op.valid_until <= event.at:
                raise ProjectConflict("availability has expired")
            self.availability = event
        elif op.step is Step.DRAFT:
            if self.availability.operation.valid_until <= event.at:
                raise ProjectConflict("availability has expired")
            self.draft = event
        elif op.step in _REVIEWS:
            if (self.stage is not Stage.REVIEW or not self.review_actor(op.step, event.actor)
                    or event.actor == self.draft.actor or event.actor in self.reviews
                    or op.artifact != self.draft.operation.artifact):
                raise ProjectConflict("review must identify the current proposal and designated reviewer")
            self.reviews[event.actor] = event
        elif op.step is Step.START:
            reviewers = {*self.plan.artists, self.plan.client_reviewer, self.plan.independent_reviewer}
            if (self.reviews.keys() != reviewers
                    or any(item.operation.step is Step.DECLINE for item in self.reviews.values())
                    or op.artifact != self.draft.operation.artifact
                    or self.availability.operation.valid_until <= event.at):
                raise ProjectConflict("production requires current availability and all independent reviews")
            self.committed_draft = self.draft
        elif op.step in {Step.DELIVER, Step.ACCEPT}:
            self._track(event)
        elif op.step is Step.FINAL_ACCEPT:
            if event.actor != self.plan.client_reviewer or len(self.accepted) != len(self.plan.milestones):
                raise ProjectConflict("final acceptance requires the client and accepted milestones")
        elif op.step is Step.CANCEL:
            if self.stage not in {Stage.LEAD, Stage.QUALIFIED, Stage.SHORTLISTED, Stage.AVAILABLE,
                                  Stage.REVIEW, Stage.PRODUCTION}:
                raise ProjectConflict("cannot cancel this project stage")
            self.cancelled, self.stage = event, Stage.CANCELLED
        elif op.step is Step.RECONCILE:
            if self.stage not in {Stage.ACCEPTED, Stage.CANCELLED}:
                raise ProjectConflict("reconciliation requires final acceptance or cancellation")
            self.stage = Stage.RECONCILED
        if op.step in _TRANSITIONS:
            self.stage = _TRANSITIONS[op.step][1]
        self.events.append(event)
        self.revision = op.revision

    def _track(self, event):
        op = event.operation
        if self.stage is not Stage.PRODUCTION:
            raise ProjectConflict("delivery requires production")
        milestone = next((item for item in self.plan.milestones if item.id == op.target), None)
        if milestone is None or milestone.id in self.accepted or not set(milestone.depends_on) <= self.accepted.keys():
            raise ProjectConflict("milestone is unavailable, already accepted, or blocked by dependencies")
        if op.step is Step.DELIVER:
            if milestone.owner != event.actor or milestone.id in self.delivered:
                raise ProjectConflict("delivery requires the milestone owner and a new submission")
            self.delivered[milestone.id] = event
        else:
            delivery = self.delivered.get(milestone.id)
            if event.actor != self.plan.client_reviewer or delivery is None or delivery.actor == event.actor:
                raise ProjectConflict("acceptance requires delivery and independent client review")
            self.accepted[milestone.id] = (event, self.committed_draft)


def _connection(path):
    if path == ":memory:":
        return sqlite3.connect(path)
    path = Path(path).absolute()
    parent = path.parent.stat()
    if parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) & 0o077:
        raise ContractError("use an owner-only journal directory outside Git")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ContractError("use an owner-only regular journal file")
        return sqlite3.connect(path)
    finally:
        os.close(fd)


class ProjectJournal:
    """Atomic appends and current authorization, using authenticated host inputs."""

    def __init__(self, path=":memory:", *,
                 authorize: Callable[[Scope, str, int, Step | View], Decision],
                 evidence_current: Callable[[Scope, str, EvidenceRef], bool],
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.authorize, self.evidence_current, self.clock = authorize, evidence_current, clock
        self.db = _connection(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS project_event (
                tenant TEXT NOT NULL, project TEXT NOT NULL, sequence INTEGER NOT NULL,
                operation_id TEXT NOT NULL, revision INTEGER NOT NULL, actor TEXT NOT NULL,
                recorded_at TEXT NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY (tenant, project, sequence), UNIQUE (tenant, project, operation_id)
            );
            CREATE TRIGGER IF NOT EXISTS no_project_update BEFORE UPDATE ON project_event
                BEGIN SELECT RAISE(ABORT, 'project events are append-only'); END;
            CREATE TRIGGER IF NOT EXISTS no_project_delete BEFORE DELETE ON project_event
                BEGIN SELECT RAISE(ABORT, 'project events are append-only'); END;
        """)

    def close(self):
        self.db.close()

    def permitted(self, scope, actor, revision, action):
        opaque_id(actor, "principal")
        try:
            return self.authorize(scope, actor, revision, action) is Decision.ALLOW
        except Exception:
            return False

    def current(self, scope, actor, evidence):
        try:
            return self.evidence_current(scope, actor, evidence) is True
        except Exception:
            return False

    def _load(self, scope):
        result = ProjectState(scope)
        rows = self.db.execute(
            "SELECT sequence, revision, actor, recorded_at, body FROM project_event "
            "WHERE tenant=? AND project=? ORDER BY sequence",
            (scope.tenant, scope.project),
        )
        for sequence, revision, actor, at, body in rows:
            event = Event(actor, _time(at), Operation.parse(json.loads(body)))
            if (sequence, revision) != (event.sequence, event.operation.revision):
                raise ProjectConflict("journal sequence is corrupt")
            result.add(event)
        return result

    def _require_current(self, state, actor, event):
        op = event.operation
        refs = [op.evidence]
        if op.plan is not None:
            refs.append(op.plan.brief)
        if op.step in {Step.SHORTLIST, Step.AVAILABILITY, Step.DRAFT, *_REVIEWS, Step.START}:
            refs.extend(item.operation.evidence for item in state.prerequisites())
            refs.append(state.plan.brief)
        if op.step is Step.START:
            if any(not self.permitted(state.scope, reviewer, state.revision, approval.operation.step)
                   for reviewer, approval in state.reviews.items()):
                raise ProjectDenied()
            refs.extend(item.operation.evidence for item in state.reviews.values())
        if op.step is Step.ACCEPT and (delivery := state.delivered.get(op.target)) is not None:
            refs.append(delivery.operation.evidence)
        if op.step is Step.FINAL_ACCEPT:
            refs.extend(item.operation.evidence for item, _ in state.accepted.values())
        if not all(self.current(state.scope, actor, ref) for ref in refs):
            raise ProjectDenied()

    def append(self, scope: Scope, actor: str, op: Operation) -> Event:
        if not self.permitted(scope, actor, op.revision, op.step):
            raise ProjectDenied()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            body = _json(op.to_wire())
            stored = self.db.execute(
                "SELECT actor, recorded_at, body FROM project_event WHERE tenant=? AND project=? AND operation_id=?",
                (scope.tenant, scope.project, op.id),
            ).fetchone()
            if stored is not None:
                if stored[0] != actor or stored[2] != body:
                    raise ProjectConflict("project operation identifier has already been used")
                if not self.current(scope, actor, op.evidence):
                    raise ProjectDenied()
                event = Event(actor, _time(stored[1]), op)
            else:
                state = self._load(scope)
                event = Event(actor, _time(_stamp(self.clock())), op)
                if op.step in _TRANSITIONS and state.stage is not _TRANSITIONS[op.step][0]:
                    raise ProjectConflict("project prerequisites are incomplete")
                if op.step in _REVIEWS and state.stage is not Stage.REVIEW:
                    raise ProjectConflict("project is not awaiting reviews")
                self._require_current(state, actor, event)
                state.add(event)
                if not self.permitted(scope, actor, op.revision, op.step):
                    raise ProjectDenied()
                self.db.execute(
                    "INSERT INTO project_event (tenant, project, sequence, operation_id, revision, actor, recorded_at, body) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (scope.tenant, scope.project, event.sequence, op.id, op.revision, actor, _stamp(event.at), body),
                )
            self.db.commit()
            return event
        except BaseException:
            self.db.rollback()
            raise

    def read(self, scope: Scope, actor: str) -> ProjectState:
        state = self._view(scope, actor, View.MANAGER)
        refs = tuple(event.operation.evidence for event in state.events)
        refs += tuple(event.operation.plan.brief for event in state.events if event.operation.plan is not None)
        if not all(self.current(scope, actor, ref) for ref in refs):
            raise ProjectDenied()
        if not self.permitted(scope, actor, state.revision, View.MANAGER):
            raise ProjectDenied()
        return state

    def _view(self, scope, actor, view):
        row = self.db.execute(
            "SELECT revision FROM project_event WHERE tenant=? AND project=? ORDER BY sequence DESC LIMIT 1",
            (scope.tenant, scope.project),
        ).fetchone()
        if row is None or not self.permitted(scope, actor, row[0], view):
            raise ProjectDenied()
        state = self._load(scope)
        if state.revision != row[0]:
            raise ProjectDenied()
        return state
