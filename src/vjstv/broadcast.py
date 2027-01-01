"""Offline broadcast scheduler. Operations and observations are synthetic records."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from hashlib import sha256
from uuid import uuid4

from .contracts import ContractError, opaque_id
from .release_policy import _canonical
from .rights import require_instant


def utc(instant: datetime) -> datetime:
    require_instant(instant)
    return instant.astimezone(timezone.utc)


class Observation(StrEnum):
    UNKNOWN = "UNKNOWN"
    STARTING = "STARTING"
    LIVE = "LIVE"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"


class AckStatus(StrEnum):
    APPLIED = "APPLIED"
    FAILED = "FAILED"
    DUPLICATE = "DUPLICATE"
    STALE = "STALE"
    EXPIRED = "EXPIRED"
    DENIED = "DENIED"


@dataclass(frozen=True, slots=True)
class Slot:
    channel: str
    asset_id: str
    starts_at: datetime
    ends_at: datetime
    rights_cleared: bool
    slot_id: str | None = None

    def __post_init__(self):
        opaque_id(self.channel, "channel")
        opaque_id(self.asset_id, "asset_id")
        object.__setattr__(self, "starts_at", utc(self.starts_at))
        object.__setattr__(self, "ends_at", utc(self.ends_at))
        if self.starts_at >= self.ends_at or type(self.rights_cleared) is not bool:
            raise ContractError("invalid schedule interval or clearance")
        if self.slot_id is None:
            identifier = sha256(
                _canonical(
                    {
                        "channel": self.channel,
                        "asset_id": self.asset_id,
                        "starts_at": self.starts_at.isoformat(),
                        "ends_at": self.ends_at.isoformat(),
                    }
                )
            )
            object.__setattr__(self, "slot_id", identifier.hexdigest())
        else:
            opaque_id(self.slot_id, "slot")


@dataclass(frozen=True, slots=True)
class Schedule:
    revision: str
    slots: tuple[Slot, ...]

    def __post_init__(self):
        opaque_id(self.revision, "revision")
        if not isinstance(self.slots, tuple) or any(
            not isinstance(slot, Slot) for slot in self.slots
        ):
            raise ContractError("schedule requires immutable slots")
        by_channel: dict[str, list[Slot]] = {}
        identifiers = set()
        for slot in self.slots:
            if not slot.rights_cleared:
                raise ContractError("schedule contains uncleared asset")
            key = slot.channel, slot.slot_id
            if key in identifiers:
                raise ContractError("schedule repeats a channel slot ID")
            identifiers.add(key)
            by_channel.setdefault(slot.channel, []).append(slot)
        for slots in by_channel.values():
            ordered = sorted(slots, key=lambda slot: slot.starts_at)
            if any(left.ends_at > right.starts_at for left, right in zip(ordered, ordered[1:])):
                raise ContractError("overlapping channel slots")

    def at(self, channel: str, now: datetime) -> Slot | None:
        now = utc(now)
        return next(
            (
                slot
                for slot in self.slots
                if slot.channel == channel and slot.starts_at <= now < slot.ends_at
            ),
            None,
        )


@dataclass(frozen=True, slots=True)
class Operation:
    operation_id: str
    channel: str
    revision: str
    generation: int
    slot_id: str
    asset_id: str
    issued_at: datetime
    expires_at: datetime

    def __post_init__(self):
        for field in ("operation_id", "channel", "revision", "slot_id", "asset_id"):
            opaque_id(getattr(self, field), field)
        object.__setattr__(self, "issued_at", utc(self.issued_at))
        object.__setattr__(self, "expires_at", utc(self.expires_at))
        if (
            type(self.generation) is not int
            or self.generation < 1
            or self.issued_at >= self.expires_at
        ):
            raise ContractError("invalid operation generation or lease")

    def to_wire(self):
        return {
            "schema_version": "1",
            **{
                field: getattr(self, field)
                for field in (
                    "operation_id",
                    "channel",
                    "revision",
                    "generation",
                    "slot_id",
                    "asset_id",
                )
            },
            "issued_at": self.issued_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class ApplyReceipt:
    operation: Operation
    applier_id: str
    applied: bool
    completed_at: datetime

    def __post_init__(self):
        if not isinstance(self.operation, Operation) or type(self.applied) is not bool:
            raise ContractError("invalid broadcast apply receipt")
        opaque_id(self.applier_id, "applier")
        object.__setattr__(self, "completed_at", utc(self.completed_at))

    def to_wire(self):
        return {
            "schema_version": "1",
            "operation": self.operation.to_wire(),
            "applier_id": self.applier_id,
            "applied": self.applied,
            "completed_at": self.completed_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class PlaybackReport:
    operation: Operation
    observer_id: str
    started_at: datetime
    observed_at: datetime
    frames_before: int
    frames_after: int
    playable: bool

    def __post_init__(self):
        if not isinstance(self.operation, Operation) or type(self.playable) is not bool:
            raise ContractError("invalid playback report")
        opaque_id(self.observer_id, "observer")
        object.__setattr__(self, "started_at", utc(self.started_at))
        object.__setattr__(self, "observed_at", utc(self.observed_at))
        if self.started_at >= self.observed_at or any(
            type(value) is not int or value < 0 for value in (self.frames_before, self.frames_after)
        ):
            raise ContractError("invalid playback observation window")

    def to_wire(self):
        return {
            "schema_version": "1",
            "operation": self.operation.to_wire(),
            "observer_id": self.observer_id,
            "started_at": self.started_at.isoformat(),
            "observed_at": self.observed_at.isoformat(),
            "frames_before": self.frames_before,
            "frames_after": self.frames_after,
            "playable": self.playable,
        }


@dataclass(slots=True)
class Channel:
    desired_revision: str | None = None
    target: Slot | None = None
    pending: Operation | None = None
    applied: ApplyReceipt | None = None
    playback: PlaybackReport | None = None
    observed: Observation = Observation.UNKNOWN
    attempts: int = 0
    next_retry_at: datetime | None = None
    last_clock: datetime | None = None

    @property
    def in_flight(self):
        return self.pending is not None

    @property
    def applied_revision(self):
        return self.applied.operation.revision if self.applied else None

    @property
    def observed_revision(self):
        return self.playback.operation.revision if self.playback else None


def _approved(check, value):
    try:
        return check(value) is True
    except Exception:
        return False


class Scheduler:
    """Proposes synthetic apply operations and tracks independent playback evidence."""

    def __init__(
        self,
        names: tuple[str, ...],
        max_attempts: int = 3,
        *,
        receipt_allowed: Callable[[ApplyReceipt], bool] = lambda _: False,
        playback_allowed: Callable[[PlaybackReport], bool] = lambda _: False,
        lease: timedelta = timedelta(seconds=10),
        freshness: timedelta = timedelta(seconds=15),
    ):
        if (
            not names
            or len(set(names)) != len(names)
            or type(max_attempts) is not int
            or not 1 <= max_attempts <= 32
        ):
            raise ContractError("invalid channel configuration")
        for interval in (lease, freshness):
            if not isinstance(interval, timedelta) or not timedelta(0) < interval <= timedelta(
                minutes=5
            ):
                raise ContractError("invalid scheduler time budget")
        self.channels = {opaque_id(name, "channel"): Channel() for name in names}
        self.max_attempts = max_attempts
        self.schedule: Schedule | None = None
        self.incidents: list[tuple[str, str]] = []
        self._generation = 0
        self._revisions = {}
        self._receipts = deque(maxlen=256)
        self._receipt_allowed = receipt_allowed
        self._playback_allowed = playback_allowed
        self._lease = lease
        self._freshness = freshness

    def stage(self, schedule: Schedule):
        if not isinstance(schedule, Schedule) or any(
            slot.channel not in self.channels for slot in schedule.slots
        ):
            raise ContractError("unknown channel or invalid schedule")
        if self.schedule == schedule:
            return False
        previous = self._revisions.get(schedule.revision)
        if previous is not None and previous != schedule:
            raise ContractError("schedule revision already names a different playlist")
        self._revisions[schedule.revision] = schedule
        self.schedule = schedule
        self._generation += 1
        for state in self.channels.values():
            state.desired_revision = schedule.revision
            self._reset_target(state, None)
        return True

    @staticmethod
    def _reset_target(state, slot):
        state.target = slot
        state.pending = None
        state.playback = None
        state.attempts = 0
        state.next_retry_at = None
        state.observed = Observation.UNKNOWN

    def _slot(self, name, now):
        return self.schedule.at(name, now) if self.schedule is not None else None

    def _matches(self, operation, slot):
        return (
            slot is not None
            and operation.generation == self._generation
            and operation.revision == self.schedule.revision
            and operation.channel == slot.channel
            and operation.slot_id == slot.slot_id
            and operation.asset_id == slot.asset_id
        )

    def pending_operation(self, name):
        return self.channels[name].pending

    def tick(self, name: str, now: datetime) -> str:
        now = utc(now)
        state = self.channels[name]
        if state.last_clock is not None and now < state.last_clock:
            return "STALE_CLOCK"
        state.last_clock = now
        slot = self._slot(name, now)
        if state.target != slot:
            self._reset_target(state, slot)
        if slot is None:
            return "NO_SCHEDULED_ASSET"
        state.observed = self.status(name, now)
        if state.applied is not None and self._matches(state.applied.operation, slot):
            return "ALREADY_APPLIED"
        if state.pending is not None:
            if now < state.pending.expires_at:
                return "IN_FLIGHT"
            self._failure(name, state, now, "apply lease expired")
        if state.attempts >= self.max_attempts:
            state.observed = Observation.DEGRADED
            return "OPERATOR_REVIEW"
        if state.next_retry_at is not None and now < state.next_retry_at:
            return "BACKOFF"
        state.pending = Operation(
            uuid4().hex,
            name,
            self.schedule.revision,
            self._generation,
            slot.slot_id,
            slot.asset_id,
            now,
            min(now + self._lease, slot.ends_at),
        )
        return "PROPOSE_APPLY"

    def _failure(self, name, state, now, reason):
        state.pending = None
        state.playback = None
        state.attempts += 1
        state.observed = Observation.DEGRADED
        state.next_retry_at = now + timedelta(seconds=min(2 ** min(state.attempts, 6), 60))
        self.incidents.append((name, reason))

    def acknowledge(self, receipt: ApplyReceipt, now: datetime) -> AckStatus:
        if not isinstance(receipt, ApplyReceipt):
            raise ContractError("a revision-bound apply receipt is required")
        now = utc(now)
        operation = receipt.operation
        state = self.channels.get(operation.channel)
        if state is None or not _approved(self._receipt_allowed, receipt):
            return AckStatus.DENIED
        if receipt in self._receipts:
            return AckStatus.DUPLICATE
        if (
            state.pending != operation
            or not self._matches(operation, self._slot(operation.channel, now))
            or state.last_clock is not None
            and now < state.last_clock
        ):
            return AckStatus.STALE
        if now >= operation.expires_at:
            return AckStatus.EXPIRED
        if not operation.issued_at <= receipt.completed_at <= now:
            return AckStatus.STALE

        state.last_clock = now
        self._receipts.append(receipt)
        if not receipt.applied:
            self._failure(operation.channel, state, now, "apply failed")
            return AckStatus.FAILED
        state.pending = None
        state.applied = receipt
        state.playback = None
        state.observed = Observation.STARTING
        state.attempts = 0
        state.next_retry_at = None
        return AckStatus.APPLIED

    def observe(self, report: PlaybackReport, now: datetime) -> bool:
        if not isinstance(report, PlaybackReport):
            raise ContractError("an independent playback report is required")
        now = utc(now)
        name = report.operation.channel
        state = self.channels.get(name)
        if (
            state is None
            or state.applied is None
            or state.applied.operation != report.operation
            or state.applied.applier_id == report.observer_id
            or not self._matches(report.operation, self._slot(name, now))
            or not state.applied.completed_at <= report.started_at < report.observed_at <= now
            or now - report.started_at > self._freshness
            or not _approved(self._receipt_allowed, state.applied)
            or state.last_clock is not None
            and now < state.last_clock
            or state.playback is not None
            and (
                report.observed_at <= state.playback.observed_at
                or report.frames_before < state.playback.frames_after
            )
            or not _approved(self._playback_allowed, report)
        ):
            return False
        state.playback = report
        state.last_clock = now
        state.observed = self.status(name, now)
        return True

    def status(self, name: str, now: datetime) -> Observation:
        now = utc(now)
        state = self.channels[name]
        slot = self._slot(name, now)
        if slot is None or (state.last_clock is not None and now < state.last_clock):
            return Observation.UNKNOWN
        if state.applied is None or not self._matches(state.applied.operation, slot):
            return Observation.DEGRADED if state.applied or state.attempts else Observation.STARTING
        if not _approved(self._receipt_allowed, state.applied):
            return Observation.UNKNOWN
        report = state.playback
        if report is None:
            return Observation.STARTING
        if now - report.observed_at > self._freshness or not _approved(
            self._playback_allowed, report
        ):
            return Observation.UNKNOWN
        if not report.playable or report.frames_after <= report.frames_before:
            return Observation.DEGRADED
        return Observation.LIVE
