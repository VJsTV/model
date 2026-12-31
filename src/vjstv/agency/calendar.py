"""Atomic local reservations, scoped availability, and simulated confirmations."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..contracts import ContractError, Decision, EvidenceRef
from ..research_ingestion import _open_private_index
from .roster import Availability, allowed, ids, utc


class ResourceKind(StrEnum):
    PERSON = "person"
    EQUIPMENT = "equipment"


class Phase(StrEnum):
    INSTALLATION = "installation"
    REHEARSAL = "rehearsal"
    SHOW = "show"
    TEARDOWN = "teardown"


class Intent(StrEnum):
    VIEW = "view"
    HOLD = "hold"
    OPTION = "priority_option"
    CONFIRM = "confirm_simulated"
    RELEASE = "release"
    CANCEL = "cancel"


class State(StrEnum):
    HELD = "held"
    OPTION = "priority_option"
    CONFIRMED = "confirmed_simulated"
    RELEASED = "released"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


def _dump(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _digest(body):
    return sha256(_dump(body).encode()).hexdigest()


def _stamp(value):
    return utc(value).isoformat(timespec="microseconds")


def _tz(value):
    try:
        return ZoneInfo(value)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise ContractError("production time requires a known IANA zone") from None


def wall_time(local: datetime, zone: str, *, fold: int | None = None) -> datetime:
    """Resolve explicit local time. Repeated hours need a chosen fold."""
    if not isinstance(local, datetime) or local.tzinfo is not None or (
        fold is not None and (type(fold) is not int or fold not in {0, 1})
    ):
        raise ContractError("invalid local production time or fold")
    tz = _tz(zone)
    instants = {}
    for value in (0, 1):
        instant = local.replace(tzinfo=tz, fold=value).astimezone(timezone.utc)
        if instant.astimezone(tz).replace(tzinfo=None) == local:
            instants[value] = instant
    if not instants or len(set(instants.values())) == 2 and fold is None:
        raise ContractError("nonexistent or ambiguous production time")
    return instants[fold or 0].astimezone(tz)


@dataclass(frozen=True, slots=True, order=True)
class Resource:
    kind: ResourceKind
    resource_id: str

    def __post_init__(self):
        ids(self.resource_id)
        if not isinstance(self.kind, ResourceKind):
            raise ContractError("invalid reservation resource")


@dataclass(frozen=True, slots=True, order=True)
class Window:
    start: datetime
    end: datetime

    def __post_init__(self):
        object.__setattr__(self, "start", utc(self.start))
        object.__setattr__(self, "end", utc(self.end))
        if self.start >= self.end:
            raise ContractError("calendar intervals are positive and half-open")

    def overlaps(self, other: Window) -> bool:
        return self.start < other.end and other.start < self.end

    def to_wire(self):
        return [_stamp(self.start), _stamp(self.end)]


@dataclass(frozen=True, slots=True)
class Block:
    phase: Phase
    window: Window
    original_zone: str

    def __post_init__(self):
        if not isinstance(self.phase, Phase) or not isinstance(self.window, Window):
            raise ContractError("invalid production phase")
        _tz(self.original_zone)

    @classmethod
    def from_wall(cls, phase, start, end, zone, *, start_fold=None, end_fold=None):
        return cls(phase, Window(wall_time(start, zone, fold=start_fold),
                                 wall_time(end, zone, fold=end_fold)), zone)

    def to_wire(self):
        return {"phase": self.phase.value, "interval_utc": self.window.to_wire(), "original_zone": self.original_zone}


@dataclass(frozen=True, slots=True)
class Demand:
    resource: Resource
    travel_before: timedelta | None
    travel_after: timedelta | None
    recovery: timedelta | None

    def __post_init__(self):
        if not isinstance(self.resource, Resource) or any(
            value is not None and (not isinstance(value, timedelta) or not timedelta(0) <= value <= timedelta(days=14))
            for value in self.buffers
        ):
            raise ContractError("invalid itinerary buffers")

    @property
    def buffers(self):
        return self.travel_before, self.travel_after, self.recovery

    def footprint(self, work):
        if None in self.buffers:
            return None
        return Window(work.start - self.travel_before, work.end + self.travel_after + self.recovery)

    def to_wire(self):
        return {
            "kind": self.resource.kind.value, "resource_id": self.resource.resource_id,
            "buffer_microseconds": [None if value is None else value // timedelta(microseconds=1)
                                    for value in self.buffers],
        }


@dataclass(frozen=True, slots=True)
class Plan:
    tenant_id: str
    project_id: str
    project_revision: str
    bundle_id: str
    blocks: tuple[Block, ...]
    demands: tuple[Demand, ...]
    site_id: str | None

    def __post_init__(self):
        ids(self.tenant_id, self.project_id, self.project_revision, self.bundle_id)
        if self.site_id is not None:
            ids(self.site_id)
        if (
            not isinstance(self.blocks, tuple) or not 1 <= len(self.blocks) <= 24
            or any(not isinstance(item, Block) for item in self.blocks)
            or not any(item.phase is Phase.SHOW for item in self.blocks)
            or not isinstance(self.demands, tuple) or not 1 <= len(self.demands) <= 64
            or any(not isinstance(item, Demand) for item in self.demands)
            or not any(item.resource.kind is ResourceKind.PERSON for item in self.demands)
            or len({item.resource for item in self.demands}) != len(self.demands)
        ):
            raise ContractError("plan needs production phases and a unique team")
        blocks = sorted(self.blocks, key=lambda row: row.window.start)
        if any(left.window.overlaps(right.window) for left, right in zip(blocks, blocks[1:])):
            raise ContractError("production phases overlap")
        phases = list(Phase)
        if any(phases.index(left.phase) > phases.index(right.phase) for left, right in zip(blocks, blocks[1:])):
            raise ContractError("production phases are out of sequence")

    @property
    def work(self):
        return Window(min(row.window.start for row in self.blocks), max(row.window.end for row in self.blocks))

    @property
    def first_occupied(self):
        return min(self.work.start - item.travel_before for item in self.demands) if all(
            item.travel_before is not None for item in self.demands
        ) else self.work.start

    def to_wire(self):
        return {
            "schema_version": "1", "tenant_id": self.tenant_id, "project_id": self.project_id,
            "project_revision": self.project_revision, "bundle_id": self.bundle_id, "site_id": self.site_id,
            "blocks": [item.to_wire() for item in sorted(self.blocks, key=lambda row: row.window.start)],
            "resources": [item.to_wire() for item in sorted(self.demands, key=lambda row: row.resource)],
        }

    @property
    def fingerprint(self):
        return _digest(self.to_wire())


def plan_from_brief(tenant_id, bundle_id, brief, durations: Mapping[Phase, timedelta], demands, site_id):
    """Use Session 22's cited milestones and explicit operator-approved durations."""
    from .briefs import BriefRevision, Field

    if not isinstance(brief, BriefRevision):
        raise ContractError("calendar plan requires a cited brief revision")
    zones = brief.get(Field.TIMEZONE)
    if zones is None:
        raise ContractError("project brief requires a known planning time zone")
    milestones = {Phase.INSTALLATION: Field.LOAD_IN, Phase.REHEARSAL: Field.REHEARSAL,
                  Phase.SHOW: Field.SHOW, Phase.TEARDOWN: Field.TEARDOWN}
    if not isinstance(durations, Mapping) or any(
        not isinstance(key, Phase) or not isinstance(duration, timedelta)
        or not timedelta(0) < duration <= timedelta(days=14)
        for key, duration in durations.items()
    ):
        raise ContractError("production phases require explicit approved lengths")
    starts = {phase: brief.get(label) for phase, label in milestones.items()}
    for question in brief.questions:
        if question.field in milestones.values() and question.priority.value == "required":
            raise ContractError("production milestone requires clarification")
    if set(durations) != {key for key, start in starts.items() if start is not None} or Phase.SHOW not in durations:
        raise ContractError("an approved duration is required for every supplied production phase")
    return Plan(tenant_id, brief.project_id, brief.revision, bundle_id,
                tuple(Block(phase, Window(utc(starts[phase]), utc(starts[phase]) + duration), zones)
                      for phase, duration in durations.items()), demands, site_id)


@dataclass(frozen=True, slots=True)
class Calendar:
    resource: Resource
    sequence: int
    evidence: EvidenceRef
    observed_at: datetime
    expires_at: datetime
    available: tuple[Window, ...]
    busy: tuple[Window, ...] = ()

    def __post_init__(self):
        if (
            not isinstance(self.resource, Resource) or type(self.sequence) is not int
            or not 1 <= self.sequence < 2**53
            or not isinstance(self.evidence, EvidenceRef) or not self.evidence.reviewed
            or utc(self.observed_at) >= utc(self.expires_at)
            or any(not isinstance(items, tuple) or len(items) > 1024
                   or any(not isinstance(item, Window) for item in items)
                   for items in (self.available, self.busy))
        ):
            raise ContractError("invalid admitted calendar snapshot")


@dataclass(frozen=True, slots=True)
class Approval:
    person_id: str
    plan_fingerprint: str
    calendar_revision: str
    expires_at: datetime
    evidence_id: str

    def __post_init__(self):
        ids(self.person_id, self.plan_fingerprint, self.calendar_revision, self.evidence_id)
        utc(self.expires_at)

    def to_wire(self):
        return {"person_id": self.person_id, "plan_fingerprint": self.plan_fingerprint,
                "calendar_revision": self.calendar_revision, "expires_at": _stamp(self.expires_at),
                "evidence_id": self.evidence_id}


@dataclass(frozen=True, slots=True)
class Command:
    event_id: str
    principal: str
    intent: Intent
    plan: Plan
    expected_version: int
    expires_at: datetime | None = None
    approvals: tuple[Approval, ...] = ()

    def __post_init__(self):
        ids(self.event_id, self.principal)
        if (
            not isinstance(self.intent, Intent) or self.intent is Intent.VIEW or not isinstance(self.plan, Plan)
            or type(self.expected_version) is not int or self.expected_version < 0
            or not isinstance(self.approvals, tuple) or len(self.approvals) > 64
            or any(not isinstance(row, Approval) for row in self.approvals)
            or self.intent is not Intent.CONFIRM and self.approvals
        ):
            raise ContractError("invalid offline calendar command")
        if self.intent in {Intent.HOLD, Intent.OPTION}:
            utc(self.expires_at)
        elif self.expires_at is not None:
            raise ContractError("this booking operation does not accept an expiry")

    def to_wire(self):
        return {
            "schema_version": "1", "event_id": self.event_id, "principal": self.principal,
            "intent": self.intent.value, "plan": self.plan.to_wire(), "expected_version": self.expected_version,
            "expires_at": _stamp(self.expires_at) if self.expires_at else None,
            "approvals": [row.to_wire() for row in sorted(self.approvals, key=lambda row: row.person_id)],
        }


@dataclass(frozen=True, slots=True)
class Receipt:
    event_id: str
    bundle_id: str
    outcome: str
    state: State | None
    version: int | None

    def to_wire(self):
        return {
            "schema_version": "1", "event_id": self.event_id, "bundle_id": self.bundle_id,
            "outcome": self.outcome, "state": self.state.value if self.state else None, "version": self.version,
        }


_SQL = """
CREATE TABLE IF NOT EXISTS talent_calendar (
  kind TEXT, resource TEXT, sequence INTEGER NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY (kind, resource)
);
CREATE TABLE IF NOT EXISTS talent_reservation (
  tenant TEXT, bundle TEXT, owner TEXT NOT NULL, fingerprint TEXT NOT NULL,
  state TEXT NOT NULL, version INTEGER NOT NULL, expires TEXT,
  site TEXT, work_start TEXT NOT NULL, work_end TEXT NOT NULL,
  PRIMARY KEY (tenant, bundle)
);
CREATE TABLE IF NOT EXISTS talent_occupancy (
  tenant TEXT, bundle TEXT, kind TEXT, resource TEXT, starts TEXT NOT NULL, ends TEXT NOT NULL,
  calendar_revision TEXT NOT NULL,
  PRIMARY KEY (tenant, bundle, kind, resource),
  FOREIGN KEY (tenant, bundle) REFERENCES talent_reservation(tenant, bundle)
);
CREATE INDEX IF NOT EXISTS talent_occupancy_resource ON talent_occupancy(kind, resource, starts, ends);
CREATE TABLE IF NOT EXISTS talent_booking_event (
  tenant TEXT, event TEXT, command_hash TEXT NOT NULL, receipt TEXT NOT NULL,
  PRIMARY KEY (tenant, event)
);
"""


class CalendarLedger:
    def __init__(
        self, path: str | Path = ":memory:", *, clock: Callable[[], datetime],
        authorize: Callable[[str, Plan, Intent], bool], current_project: Callable[[str, str], str | None],
        admit_calendar: Callable[[Resource, EvidenceRef], bool],
        approve_person: Callable[[Approval, Plan], bool],
        transfer_time: Callable[[Resource, str, str], timedelta | None] = lambda *_: None,
    ):
        self._clock, self._authorize, self._current_project = clock, authorize, current_project
        self._admit, self._approval, self._transfer = admit_calendar, approve_person, transfer_time
        self._db = _open_private_index(path)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(_SQL)

    def close(self):
        self._db.close()

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.commit()
        finally:
            if self._db.in_transaction:
                self._db.rollback()

    @staticmethod
    def _resource_key(resource):
        return resource.kind.value, resource.resource_id

    @staticmethod
    def _window(row):
        return Window(*(datetime.fromisoformat(value) for value in row))

    def publish(self, calendar: Calendar) -> bool:
        """Trusted calendar intake. Refuse stale generations and equivocation."""
        ref = calendar.evidence
        if utc(calendar.observed_at) > utc(self._clock()) or not allowed(self._admit, calendar.resource, ref):
            raise PermissionError("calendar source unavailable")
        key = self._resource_key(calendar.resource)
        payload = _dump({
            "evidence": {"schema_version": "1", "evidence_id": ref.evidence_id,
                         "source_revision": ref.source_revision, "locator": ref.locator,
                         "classification": ref.classification.value, "reviewed": ref.reviewed},
            "observed": _stamp(calendar.observed_at), "expires": _stamp(calendar.expires_at),
            "available": [item.to_wire() for item in sorted(calendar.available)],
            "busy": [item.to_wire() for item in sorted(calendar.busy)],
        })
        with self._transaction():
            prior = self._db.execute(
                "SELECT sequence, payload FROM talent_calendar WHERE kind=? AND resource=?", key,
            ).fetchone()
            if prior is not None:
                if calendar.sequence < prior["sequence"]:
                    return False
                if calendar.sequence == prior["sequence"]:
                    if prior["payload"] != payload:
                        raise ContractError("conflicting calendar generation")
                    return False
                if _stamp(calendar.observed_at) < json.loads(prior["payload"])["observed"]:
                    raise ContractError("calendar observation moved backwards")
            self._db.execute("INSERT OR REPLACE INTO talent_calendar VALUES (?, ?, ?, ?)",
                             (*key, calendar.sequence, payload))
            return True

    @staticmethod
    def _covers(windows, footprint):
        bound = footprint.start
        for current in windows:
            if current.end <= bound:
                continue
            if current.start > bound:
                return False
            bound = current.end
            if bound >= footprint.end:
                return True
        return False

    def _calendar(self, resource, footprint, now):
        row = self._db.execute(
            "SELECT sequence, payload FROM talent_calendar WHERE kind=? AND resource=?", self._resource_key(resource),
        ).fetchone()
        if row is None:
            return Availability.NEEDS_CONFIRMATION, None
        data = json.loads(row["payload"])
        if not data["observed"] <= _stamp(now) < data["expires"] or not allowed(
            self._admit, resource, EvidenceRef.parse(data["evidence"])
        ):
            return Availability.NEEDS_CONFIRMATION, None
        if any(self._window(item).overlaps(footprint) for item in data["busy"]):
            return Availability.UNAVAILABLE, None
        if not self._covers((self._window(item) for item in data["available"]), footprint):
            return Availability.NEEDS_CONFIRMATION, None
        return Availability.AVAILABLE, _digest([row["sequence"], data])

    def _occupancy(self, plan, demand, footprint, now, ignore_self):
        params = (*self._resource_key(demand.resource), _stamp(now))
        sql = (
            "SELECT o.tenant,o.bundle,o.starts,o.ends,r.site,r.work_start,r.work_end FROM talent_occupancy o "
            "JOIN talent_reservation r USING(tenant,bundle) WHERE o.kind=? AND o.resource=? "
            "AND (r.state='confirmed_simulated' OR (r.state IN ('held','priority_option') AND r.expires>?)) "
        )
        if ignore_self:
            sql += "AND NOT (o.tenant=? AND o.bundle=?) "
            params += (plan.tenant_id, plan.bundle_id)
        conflict = self._db.execute(sql + "AND o.starts < ? AND o.ends > ? LIMIT 1",
                                    (*params, _stamp(footprint.end), _stamp(footprint.start))).fetchone()
        if conflict:
            return Availability.UNAVAILABLE
        if demand.resource.kind is not ResourceKind.PERSON or plan.site_id is None:
            return Availability.AVAILABLE
        # A person's closest onsite predecessor and successor establish relocation requirements.
        work = plan.work
        before = self._db.execute(sql + "AND r.site IS NOT NULL AND r.work_end <= ? "
                                        "ORDER BY r.work_end DESC LIMIT 1", (*params, _stamp(work.start))).fetchone()
        after = self._db.execute(sql + "AND r.site IS NOT NULL AND r.work_start >= ? "
                                       "ORDER BY r.work_start LIMIT 1", (*params, _stamp(work.end))).fetchone()
        state = Availability.AVAILABLE
        for other, preceding in ((before, True), (after, False)):
            if other is None or other["site"] == plan.site_id:
                continue
            origin, destination = (other["site"], plan.site_id) if preceding else (plan.site_id, other["site"])
            gap = (work.start - datetime.fromisoformat(other["work_end"]) if preceding
                   else datetime.fromisoformat(other["work_start"]) - work.end)
            try:
                travel = self._transfer(demand.resource, origin, destination)
            except Exception:
                travel = None
            if not isinstance(travel, timedelta) or travel < timedelta(0):
                state = Availability.NEEDS_CONFIRMATION
            elif gap < travel:
                return Availability.UNAVAILABLE
        return state

    def _probe(self, plan, now, ignore_self=False):
        status, claims = Availability.AVAILABLE, []
        for demand in plan.demands:
            footprint = demand.footprint(plan.work)
            if footprint is None:
                status = Availability.NEEDS_CONFIRMATION
                continue
            occupied = self._occupancy(plan, demand, footprint, now, ignore_self)
            state, revision = self._calendar(demand.resource, footprint, now)
            if Availability.UNAVAILABLE in (occupied, state):
                return Availability.UNAVAILABLE, ()
            if Availability.NEEDS_CONFIRMATION in (occupied, state):
                status = Availability.NEEDS_CONFIRMATION
            else:
                claims.append((demand.resource, footprint, revision))
        return status, tuple(claims) if status is Availability.AVAILABLE else ()

    def _plan_current(self, plan):
        try:
            return self._current_project(plan.tenant_id, plan.project_id) == plan.project_revision
        except Exception:
            return False

    def availability(self, principal: str, plan: Plan) -> Availability:
        """The matching surface never releases other bookings, calendars or equipment owners."""
        ids(principal)
        if not isinstance(plan, Plan) or not allowed(self._authorize, principal, plan, Intent.VIEW):
            return Availability.NEEDS_CONFIRMATION
        with self._transaction():
            if not self._plan_current(plan):
                return Availability.NEEDS_CONFIRMATION
            state, _ = self._probe(plan, utc(self._clock()))
            if not self._plan_current(plan) or not allowed(self._authorize, principal, plan, Intent.VIEW):
                return Availability.NEEDS_CONFIRMATION
            return state

    @staticmethod
    def _current_state(row, now):
        state = State(row["state"])
        if state in {State.HELD, State.OPTION} and row["expires"] <= _stamp(now):
            return State.EXPIRED
        return state

    def _change_state(self, plan, state, version, expiry=None):
        self._db.execute("UPDATE talent_reservation SET state=?, version=?, expires=? WHERE tenant=? AND bundle=?",
                         (state.value, version, _stamp(expiry) if expiry else None, plan.tenant_id, plan.bundle_id))

    def _approved(self, command, claims, now):
        people = {resource.resource_id: rev for resource, _, rev in claims if resource.kind is ResourceKind.PERSON}
        acknowledgments = {row.person_id: row for row in command.approvals}
        return len(acknowledgments) == len(command.approvals) and acknowledgments.keys() == people.keys() and all(
            row.plan_fingerprint == command.plan.fingerprint and row.calendar_revision == people[row.person_id]
            and utc(row.expires_at) > now and allowed(self._approval, row, command.plan)
            for row in command.approvals
        )

    def _claim_map(self, plan):
        return {
            Resource(ResourceKind(row["kind"]), row["resource"]): row["calendar_revision"]
            for row in self._db.execute(
                "SELECT kind,resource,calendar_revision FROM talent_occupancy WHERE tenant=? AND bundle=?",
                (plan.tenant_id, plan.bundle_id),
            )
        }

    def approval_basis(self, principal: str, plan: Plan) -> dict | None:
        """Return opaque terms for the owner to prepare simulated person confirmations."""
        ids(principal)
        if not isinstance(plan, Plan) or not allowed(self._authorize, principal, plan, Intent.CONFIRM):
            return None
        with self._transaction():
            row = self._db.execute(
                "SELECT * FROM talent_reservation WHERE tenant=? AND bundle=?", (plan.tenant_id, plan.bundle_id)
            ).fetchone()
            now = utc(self._clock())
            if (
                row is None or row["owner"] != principal or row["fingerprint"] != plan.fingerprint
                or self._current_state(row, now) not in {State.HELD, State.OPTION}
                or not self._plan_current(plan)
            ):
                return None
            status, claims = self._probe(plan, now, ignore_self=True)
            if (
                status is not Availability.AVAILABLE
                or self._claim_map(plan) != {resource: rev for resource, _, rev in claims}
                or not allowed(self._authorize, principal, plan, Intent.CONFIRM)
            ):
                return None
            return {
                "plan_fingerprint": plan.fingerprint, "version": row["version"], "expires_at": row["expires"],
                "people": {resource.resource_id: rev for resource, _, rev in claims
                           if resource.kind is ResourceKind.PERSON},
            }

    def _execute(self, command, now):
        plan = command.plan
        result = lambda outcome, state=None, version=None: Receipt(
            command.event_id, plan.bundle_id, outcome, state, version,
        )
        key = plan.tenant_id, plan.bundle_id
        existing = self._db.execute("SELECT * FROM talent_reservation WHERE tenant=? AND bundle=?", key).fetchone()
        if not allowed(self._authorize, command.principal, plan, command.intent):
            return result("access_unavailable")
        if command.intent is Intent.HOLD:
            if existing is not None or command.expected_version != 0:
                return result("version_conflict")
            if not now < utc(command.expires_at) <= min(now + timedelta(days=30), plan.first_occupied):
                return result("invalid_expiry")
            if not self._plan_current(plan):
                return result("project_revision_stale")
            status, claims = self._probe(plan, now)
            if status is not Availability.AVAILABLE:
                return result(status.value)
            checked_at = utc(self._clock())
            if (
                checked_at >= utc(command.expires_at) or not self._plan_current(plan)
                or not allowed(self._authorize, command.principal, plan, command.intent)
            ):
                return result("access_unavailable")
            if self._probe(plan, checked_at) != (Availability.AVAILABLE, claims):
                return result(Availability.NEEDS_CONFIRMATION.value)
            self._db.execute(
                "INSERT INTO talent_reservation VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*key, command.principal, plan.fingerprint, State.HELD.value, 1, _stamp(command.expires_at),
                 plan.site_id, _stamp(plan.work.start), _stamp(plan.work.end)),
            )
            self._db.executemany("INSERT INTO talent_occupancy VALUES (?, ?, ?, ?, ?, ?, ?)", (
                (*key, *self._resource_key(resource), _stamp(footprint.start), _stamp(footprint.end), revision)
                for resource, footprint, revision in claims
            ))
            return result("accepted", State.HELD, 1)
        if existing is None or existing["owner"] != command.principal or existing["fingerprint"] != plan.fingerprint:
            return result("access_unavailable")
        current = self._current_state(existing, now)
        version = existing["version"]
        if command.expected_version != version:
            return result("version_conflict", current, version)
        if command.intent is Intent.CANCEL and current is State.CONFIRMED:
            self._change_state(plan, State.CANCELLED, version + 1)
            return result("accepted", State.CANCELLED, version + 1)
        if current not in {State.HELD, State.OPTION}:
            return result("transition_unavailable", current, version)
        if command.intent is Intent.RELEASE:
            self._change_state(plan, State.RELEASED, version + 1)
            return result("accepted", State.RELEASED, version + 1)
        if not self._plan_current(plan):
            self._change_state(plan, State.RELEASED, version + 1)
            return result("project_revision_stale", State.RELEASED, version + 1)
        if command.intent is Intent.OPTION and (
            current is not State.HELD or not now < utc(command.expires_at) <= min(now + timedelta(days=30), plan.first_occupied)
        ):
            return result("transition_unavailable", current, version)
        if command.intent not in {Intent.OPTION, Intent.CONFIRM}:
            return result("transition_unavailable", current, version)
        status, claims = self._probe(plan, now, ignore_self=True)
        if not allowed(self._authorize, command.principal, plan, command.intent):
            return result("access_unavailable")
        if status is not Availability.AVAILABLE or self._claim_map(plan) != {resource: rev for resource, _, rev in claims}:
            self._change_state(plan, State.RELEASED, version + 1)
            return result("team_requires_fresh_hold", State.RELEASED, version + 1)
        current_time = utc(self._clock())
        if (
            not self._plan_current(plan) or not allowed(self._authorize, command.principal, plan, command.intent)
            or self._current_state(existing, current_time) is State.EXPIRED
        ):
            return result("authority_changed")
        if self._probe(plan, current_time, ignore_self=True) != (Availability.AVAILABLE, claims):
            self._change_state(plan, State.RELEASED, version + 1)
            return result("team_requires_fresh_hold", State.RELEASED, version + 1)
        if command.intent is Intent.CONFIRM and (
            current_time >= plan.first_occupied or not self._approved(command, claims, current_time)
        ):
            self._change_state(plan, State.RELEASED, version + 1)
            return result("team_confirmation_required", State.RELEASED, version + 1)
        if command.intent is Intent.OPTION and current_time >= utc(command.expires_at):
            return result("invalid_expiry", current, version)
        final_time = utc(self._clock())
        if (
            not self._plan_current(plan) or not allowed(self._authorize, command.principal, plan, command.intent)
            or self._current_state(existing, final_time) is State.EXPIRED
        ):
            return result("authority_changed")
        if command.intent is Intent.CONFIRM and (
            final_time >= plan.first_occupied or any(utc(row.expires_at) <= final_time for row in command.approvals)
        ):
            self._change_state(plan, State.RELEASED, version + 1)
            return result("team_confirmation_required", State.RELEASED, version + 1)
        if command.intent is Intent.OPTION and final_time >= utc(command.expires_at):
            return result("invalid_expiry", current, version)
        next_state = State.OPTION if command.intent is Intent.OPTION else State.CONFIRMED
        self._change_state(plan, next_state, version + 1, command.expires_at)
        return result("accepted", next_state, version + 1)

    def apply(self, command: Command) -> Receipt:
        """Serialize checks and writes. Exact replay returns a historical receipt."""
        if not isinstance(command, Command):
            raise ContractError("typed offline calendar command required")
        plan = command.plan
        unavailable = Receipt(command.event_id, plan.bundle_id, "access_unavailable", None, None)
        if not allowed(self._authorize, command.principal, plan, command.intent):
            return unavailable
        with self._transaction():
            existing = self._db.execute(
                "SELECT command_hash,receipt FROM talent_booking_event WHERE tenant=? AND event=?",
                (plan.tenant_id, command.event_id),
            ).fetchone()
            digest = _digest(command.to_wire())
            if existing is not None:
                if existing["command_hash"] != digest or not allowed(
                    self._authorize, command.principal, plan, command.intent
                ):
                    return unavailable
                stored = json.loads(existing["receipt"])
                state = State(stored["state"]) if stored["state"] else None
                return Receipt(command.event_id, plan.bundle_id, stored["outcome"], state, stored["version"])
            result = self._execute(command, utc(self._clock()))
            self._db.execute("INSERT INTO talent_booking_event VALUES (?, ?, ?, ?)",
                             (plan.tenant_id, command.event_id, digest, _dump(result.to_wire())))
            return result


def agency_calendar_access(policy, context_for, equipment_allowed):
    """Reuse current agency grants while keeping simulated approvals separately bound."""
    from .policy import Action, AgencyContext, Field, Purpose

    def authorize(principal, plan, intent):
        action = Action.READ if intent is Intent.VIEW else Action.DRAFT
        for demand in plan.demands:
            resource = demand.resource
            if resource.kind is ResourceKind.EQUIPMENT:
                if not allowed(equipment_allowed, principal, plan, resource, intent):
                    return False
                continue
            context = context_for(principal, plan, resource, action)
            if (
                not isinstance(context, AgencyContext)
                or (context.tenant_id, context.actor_id, context.project_id, context.subject_id)
                != (plan.tenant_id, principal, plan.project_id, resource.resource_id)
                or context.purpose not in {Purpose.MATCHING, Purpose.TALENT}
                or (
                    not context.field_scope & {Field.FIT, Field.AVAILABILITY}
                    if intent is Intent.VIEW else Field.AVAILABILITY not in context.field_scope
                )
                or policy.authorize(principal, context, action).result is not Decision.ALLOW
            ):
                return False
        return True

    return authorize
