"""Offline broadcast scheduling and recovery model. No host or media operations."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from .contracts import ContractError, opaque_id

class Observation(str, Enum):
    UNKNOWN = "UNKNOWN"
    STARTING = "STARTING"
    LIVE = "LIVE"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"

@dataclass(frozen=True, slots=True)
class Slot:
    channel: str
    asset_id: str
    starts_at: datetime
    ends_at: datetime
    rights_cleared: bool

    def __post_init__(self):
        opaque_id(self.channel, "channel")
        opaque_id(self.asset_id, "asset_id")
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ContractError("schedule timestamps must be timezone aware")
        if self.starts_at >= self.ends_at:
            raise ContractError("invalid schedule interval")
        if not isinstance(self.rights_cleared, bool):
            raise ContractError("rights_cleared must be a boolean")

@dataclass(frozen=True, slots=True)
class Schedule:
    revision: str
    slots: tuple[Slot, ...]

    def __post_init__(self):
        opaque_id(self.revision, "revision")
        by_channel: dict[str, list[Slot]] = {}
        for slot in self.slots:
            if not slot.rights_cleared:
                raise ContractError("schedule contains uncleared asset")
            by_channel.setdefault(slot.channel, []).append(slot)
        for slots in by_channel.values():
            ordered = sorted(slots, key=lambda s: s.starts_at)
            if any(a.ends_at > b.starts_at for a,b in zip(ordered, ordered[1:])):
                raise ContractError("overlapping channel slots")

    def at(self, channel: str, now: datetime) -> Slot | None:
        if now.tzinfo is None:
            raise ContractError("clock must be timezone aware")
        return next((s for s in self.slots if s.channel == channel and s.starts_at <= now < s.ends_at), None)

@dataclass(slots=True)
class Channel:
    desired_revision: str | None = None
    applied_revision: str | None = None
    last_seen_frame: int | None = None
    observed: Observation = Observation.UNKNOWN
    attempts: int = 0
    next_retry_at: datetime | None = None
    in_flight: bool = False

class Scheduler:
    """Tracks only proposed transitions; it never restarts or controls a real stream."""
    def __init__(self, names: tuple[str, ...], max_attempts: int = 3):
        if len(set(names)) != len(names) or not names or max_attempts < 1:
            raise ContractError("invalid channel configuration")
        self.channels = {name: Channel() for name in names}
        self.max_attempts = max_attempts
        self.schedule: Schedule | None = None
        self.incidents: list[tuple[str, str]] = []

    def stage(self, schedule: Schedule):
        if any(s.channel not in self.channels for s in schedule.slots):
            raise ContractError("unknown channel")
        # All-or-nothing validation occurs in Schedule.__post_init__.
        self.schedule = schedule
        for state in self.channels.values():
            state.desired_revision = schedule.revision

    def tick(self, name: str, now: datetime) -> str:
        state = self.channels[name]
        if self.schedule is None or self.schedule.at(name, now) is None:
            return "NO_SCHEDULED_ASSET"
        if state.applied_revision == state.desired_revision:
            return "ALREADY_APPLIED"
        if state.in_flight:
            return "IN_FLIGHT"
        if state.attempts >= self.max_attempts:
            state.observed = Observation.DEGRADED
            return "OPERATOR_REVIEW"
        if state.next_retry_at is not None and now < state.next_retry_at:
            return "BACKOFF"
        state.in_flight = True
        return "PROPOSE_APPLY"

    def acknowledge(self, name: str, now: datetime, success: bool, advanced_frames: bool):
        state = self.channels[name]
        if not state.in_flight:
            raise ContractError("unexpected acknowledgment")
        state.in_flight = False
        if success and advanced_frames:
            state.applied_revision = state.desired_revision
            state.observed = Observation.LIVE
            state.attempts = 0
            state.next_retry_at = None
        else:
            state.attempts += 1
            state.observed = Observation.DEGRADED
            state.next_retry_at = now + timedelta(seconds=min(2 ** state.attempts, 60))
            self.incidents.append((name, "apply failed or media frozen"))

    def observe(self, name: str, heartbeat_fresh: bool, advanced_frames: bool):
        state = self.channels[name]
        if not heartbeat_fresh:
            state.observed = Observation.UNKNOWN
        elif not advanced_frames:
            state.observed = Observation.DEGRADED
        elif state.applied_revision is not None and state.applied_revision == state.desired_revision:
            state.observed = Observation.LIVE
        elif state.applied_revision is not None:
            state.observed = Observation.DEGRADED
        else:
            state.observed = Observation.STARTING
        return state.observed
