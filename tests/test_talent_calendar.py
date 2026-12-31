from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from vjstv.agency.calendar import (
    Approval, Block, Calendar, CalendarLedger, Command, Demand, Intent, Phase, Plan, Resource,
    ResourceKind, State, Window, wall_time,
)
from vjstv.agency.roster import Availability
from vjstv.contracts import ContractError, EvidenceRef, Visibility, require_version


FIXTURE = Path(__file__).parent / "fixtures" / "talent" / "calendars.v1.json"
ZERO = timedelta(0)
HOUR = timedelta(hours=1)


class CalendarFixture:
    def __init__(self):
        raw = json.loads(FIXTURE.read_bytes())
        require_version(raw["schema_version"])
        self.now = datetime.fromisoformat(raw["clock"])
        self.show = datetime.fromisoformat(raw["show_start"])
        self.tenant, self.project, self.revision, self.zone = (
            raw[name] for name in ("tenant", "project", "revision", "zone")
        )
        self.artist = Resource(ResourceKind.PERSON, raw["resources"][0])
        self.crew = Resource(ResourceKind.PERSON, raw["resources"][1])
        self.projector = Resource(ResourceKind.EQUIPMENT, raw["resources"][2])
        self.resources = self.artist, self.crew, self.projector
        self.permission = True
        self.refused = set()
        self.travel = timedelta(hours=18)

    def ledger(self, path=":memory:"):
        return CalendarLedger(
            path, clock=lambda: self.now,
            authorize=lambda who, plan, intent: who in {"manager", "other-manager"} and self.permission,
            current_project=lambda *_: self.revision,
            admit_calendar=lambda resource, ref: resource not in self.refused,
            approve_person=lambda ref, plan: ref.evidence_id == f"approved-{ref.person_id}",
            transfer_time=lambda *_: self.travel,
        )

    def calendar(self, resource, sequence=1, **overrides):
        return replace(Calendar(
            resource, sequence, EvidenceRef(
                "calendar-" + resource.resource_id, f"source-r{sequence}", "fixture/private",
                Visibility.PRIVATE, True,
            ), self.now - HOUR, self.now + timedelta(days=14),
            (Window(self.now, self.now + timedelta(days=30)),),
        ), **overrides)

    def plan(self, bundle="bundle", *, starts=None, resources=None, site="paris-venue", travel=ZERO, delay=ZERO):
        start = starts or self.show
        rows = (self.resources if resources is None else resources)
        return Plan(
            self.tenant, self.project, self.revision, bundle,
            (
                Block(Phase.INSTALLATION, Window(start - 4 * HOUR, start - 3 * HOUR), self.zone),
                Block(Phase.REHEARSAL, Window(start - 2 * HOUR, start - HOUR), self.zone),
                Block(Phase.SHOW, Window(start, start + HOUR), self.zone),
                Block(Phase.TEARDOWN, Window(start + HOUR, start + 2 * HOUR), self.zone),
            ),
            tuple(Demand(resource, travel if resource.kind is ResourceKind.PERSON else ZERO, ZERO, delay)
                  for resource in rows), site,
        )

    def hold(self, plan, principal="manager"):
        return Command("hold-" + plan.bundle_id, principal, Intent.HOLD, plan, 0,
                       self.now + timedelta(days=2))

    def approvals(self, ledger, plan, principal="manager"):
        basis = ledger.approval_basis(principal, plan)
        return tuple(Approval(key, basis["plan_fingerprint"], revision, self.now + HOUR, f"approved-{key}")
                     for key, revision in basis["people"].items())


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.f = CalendarFixture()
        self.ledger = self.f.ledger()
        self.addCleanup(self.ledger.close)
        for resource in self.f.resources:
            self.ledger.publish(self.f.calendar(resource))

    def test_calendar_unknown_and_busy_have_independent_outcomes(self):
        missing = Resource(ResourceKind.PERSON, "missing")
        plan = self.f.plan(resources=(missing,))
        self.assertEqual(self.ledger.availability("manager", plan), Availability.NEEDS_CONFIRMATION)
        busy = Window(self.f.show, self.f.show + HOUR)
        stale = self.f.calendar(self.f.artist, 2, expires_at=self.f.now)
        self.ledger.publish(stale)
        own = self.f.plan(resources=(self.f.artist,))
        self.assertEqual(self.ledger.availability("manager", own), Availability.NEEDS_CONFIRMATION)
        current = self.f.calendar(self.f.artist, 3, busy=(busy,))
        self.ledger.publish(current)
        self.assertEqual(self.ledger.availability("manager", own), Availability.UNAVAILABLE)
        self.assertEqual(self.ledger.apply(self.f.hold(own)).outcome, "unavailable")

    def test_team_bundle_prioritized_confirmed_then_cancelled(self):
        f = self.f
        plan = f.plan()
        hold = f.hold(plan)
        first = self.ledger.apply(hold)
        self.assertEqual((first.state, first.version), (State.HELD, 1))
        self.assertEqual(self.ledger.apply(hold), first)
        other = f.plan("equipment-competing", resources=(f.crew, f.projector))
        other = replace(other, tenant_id="second-tenant")
        self.assertEqual(self.ledger.availability("other-manager", other), Availability.UNAVAILABLE)
        option = self.ledger.apply(Command("option", "manager", Intent.OPTION, plan, first.version,
                                           f.now + timedelta(days=4)))
        self.assertEqual((option.state, option.version), (State.OPTION, 2))
        approvals = f.approvals(self.ledger, plan)
        booked = self.ledger.apply(Command("confirm", "manager", Intent.CONFIRM, plan, option.version,
                                           approvals=approvals))
        self.assertEqual((booked.state, booked.version), (State.CONFIRMED, 3))
        self.assertEqual(self.ledger.availability("other-manager", other), Availability.UNAVAILABLE)
        cancelled = self.ledger.apply(Command("cancel", "manager", Intent.CANCEL, plan, booked.version))
        self.assertEqual(cancelled.state, State.CANCELLED)
        self.assertEqual(self.ledger.availability("other-manager", other), Availability.AVAILABLE)

    def test_partial_confirmation_releases_every_person_and_equipment(self):
        plan = self.f.plan()
        trial = self.ledger.apply(self.f.hold(plan))
        consent = self.f.approvals(self.ledger, plan)[:1]
        failed = self.ledger.apply(Command("partial", "manager", Intent.CONFIRM, plan, trial.version,
                                           approvals=consent))
        self.assertEqual((failed.state, failed.outcome), (State.RELEASED, "team_confirmation_required"))
        self.assertEqual(self.ledger.availability("manager", self.f.plan("all-capacity-free")), Availability.AVAILABLE)

    def test_approval_is_invalidated_by_new_calendar_or_brief_revision(self):
        plan = self.f.plan()
        trial = self.ledger.apply(self.f.hold(plan))
        consent = self.f.approvals(self.ledger, plan)
        self.ledger.publish(self.f.calendar(self.f.artist, 2))
        failed = self.ledger.apply(Command("new-calendar", "manager", Intent.CONFIRM, plan, trial.version,
                                           approvals=consent))
        self.assertEqual((failed.state, failed.outcome), (State.RELEASED, "team_requires_fresh_hold"))
        other = self.f.plan("next")
        self.ledger.apply(self.f.hold(other))
        self.f.revision = "brief-v2"
        revised = self.ledger.apply(Command("old-brief", "manager", Intent.OPTION, other, 1,
                                             self.f.now + HOUR))
        self.assertEqual((revised.state, revised.outcome), (State.RELEASED, "project_revision_stale"))

    def test_expired_hold_is_freed_and_exact_event_replay_cannot_restart_it(self):
        plan = self.f.plan()
        command = replace(self.f.hold(plan), expires_at=self.f.now + HOUR)
        self.ledger.apply(command)
        self.f.now += HOUR
        self.assertEqual(self.ledger.availability("manager", plan), Availability.AVAILABLE)
        result = self.ledger.apply(Command("late-option", "manager", Intent.OPTION, plan, 1, self.f.now + HOUR))
        self.assertEqual(result.state, State.EXPIRED)
        self.assertEqual(self.ledger.apply(command).state, State.HELD)
        self.assertEqual(self.ledger.availability("manager", plan), Availability.AVAILABLE)
        self.assertEqual(self.ledger.apply(replace(command, expires_at=self.f.now + HOUR)).outcome,
                         "access_unavailable")

    def test_tour_transfers_and_explicit_recovery_buffers_block_adjacent_work(self):
        f = self.f
        paris = f.plan("paris", resources=(f.artist,), delay=2 * HOUR)
        self.ledger.apply(f.hold(paris))
        next_show = f.plan("tokyo", resources=(f.artist,), site="tokyo-venue", starts=f.show + 12 * HOUR)
        self.assertEqual(self.ledger.availability("manager", next_show), Availability.UNAVAILABLE)
        f.travel = None
        self.assertEqual(self.ledger.availability("manager", next_show), Availability.NEEDS_CONFIRMATION)
        remote = replace(next_show, site_id=None)
        self.assertEqual(self.ledger.availability("manager", remote), Availability.AVAILABLE)
        recovery_conflict = f.plan("rushed", resources=(f.artist,), site=None, starts=f.show + 7 * HOUR)
        self.assertEqual(self.ledger.availability("manager", recovery_conflict), Availability.UNAVAILABLE)
        unknown = f.plan("no-journey", resources=(f.artist,), travel=None, starts=f.show + 40 * HOUR)
        self.assertEqual(self.ledger.availability("manager", unknown), Availability.NEEDS_CONFIRMATION)

    def test_dst_fold_gap_and_overnight_teardown(self):
        repeated = datetime(2027, 10, 31, 2, 10)
        earlier = wall_time(repeated, "Europe/Paris", fold=0)
        later = wall_time(repeated, "Europe/Paris", fold=1)
        self.assertEqual(later.timestamp() - earlier.timestamp(), 3600)
        for wall in (repeated, datetime(2027, 3, 28, 2, 30)):
            with self.assertRaises(ContractError):
                wall_time(wall, "Europe/Paris")
        offsite = Block.from_wall(Phase.TEARDOWN, datetime(2027, 1, 21, 23, 30),
                                  datetime(2027, 1, 22, 1, 10), "Europe/Paris")
        self.assertEqual(offsite.window.end - offsite.window.start, timedelta(minutes=100))
        self.assertEqual(offsite.original_zone, "Europe/Paris")

    def test_dst_fold_reservations_compete_by_instant_instead_of_local_label(self):
        f = self.f
        f.now = datetime.fromisoformat("2027-10-29T12:00:00+00:00")
        self.ledger.publish(f.calendar(f.artist, 2))
        local_start = datetime(2027, 10, 31, 2, 0)
        local_end = datetime(2027, 10, 31, 2, 30)
        plans = [
            replace(f.plan(f"fold-{fold}", resources=(f.artist,)), blocks=(
                Block.from_wall(Phase.SHOW, local_start, local_end, "Europe/Paris",
                                start_fold=fold, end_fold=fold),
            ))
            for fold in (0, 1)
        ]
        for plan in plans:
            command = replace(f.hold(plan), expires_at=f.now + HOUR)
            self.assertEqual(self.ledger.apply(command).state, State.HELD)
        self.assertEqual(self.ledger.availability("manager", plans[0]), Availability.UNAVAILABLE)

    def test_concurrent_holds_and_confirmations_have_one_winner(self):
        f = self.f
        with TemporaryDirectory() as directory:
            path = Path(directory) / "reservations.sqlite3"
            bootstrap = f.ledger(path)
            for resource in f.resources:
                bootstrap.publish(f.calendar(resource))
            bootstrap.close()
            start = Barrier(2)

            def book(label):
                ledger = f.ledger(path)
                try:
                    plan = f.plan(label, resources=(f.artist,))
                    start.wait(timeout=5)
                    hold = ledger.apply(f.hold(plan))
                    if hold.state is State.HELD:
                        ack = f.approvals(ledger, plan)
                        return ledger.apply(Command("confirm-" + label, "manager", Intent.CONFIRM, plan, 1,
                                                    approvals=ack))
                    return hold
                finally:
                    ledger.close()

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(book, ("concurrent-a", "concurrent-b"), timeout=15))
            self.assertEqual(sum(row.state is State.CONFIRMED for row in results), 1)
            self.assertEqual(sum(row.outcome == "unavailable" for row in results), 1)
