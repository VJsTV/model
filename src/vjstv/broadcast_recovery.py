"""Transactional channel recovery rehearsals using synthetic control and playback receipts."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
from uuid import uuid4

from .broadcast import (
    AckStatus,
    ApplyReceipt,
    Observation,
    Operation,
    PlaybackReport,
    Schedule,
    Scheduler,
    utc,
)
from .broadcast_schedule import AcceptedPlaylist, PlaylistBook, ProgrammeRights, Window
from .broadcast_security import Action, AuthenticatedPeer
from .contracts import ContractError


@dataclass(frozen=True, slots=True)
class RecoveryPolicy:
    primary_attempts: int = 3
    fallback_attempts: int = 2
    lease_seconds: int = 10
    startup_seconds: int = 12
    freshness_seconds: int = 15
    max_backoff_seconds: int = 30

    def __post_init__(self):
        if any(
            type(value) is not int or not 1 <= value <= high
            for value, high in (
                (self.primary_attempts, 8),
                (self.fallback_attempts, 8),
                (self.lease_seconds, 60),
                (self.startup_seconds, 60),
                (self.freshness_seconds, 60),
                (self.max_backoff_seconds, 60),
            )
        ):
            raise ContractError("invalid bounded recovery parameters")


@dataclass(frozen=True, slots=True)
class ChannelView:
    channel: str
    desired_revision: int | None
    applied_revision: int | None
    observed_revision: int | None
    observation: Observation
    mode: str


@dataclass(frozen=True, slots=True)
class Tick:
    decision: str
    view: ChannelView
    operation: Operation | None = None


@dataclass(frozen=True, slots=True)
class Incident:
    channel: str
    revision: int
    window: str
    code: str
    detected_at: datetime
    restored_at: datetime | None
    owner: str = "broadcast_operator"

    @property
    def seconds_to_restore(self):
        return (self.restored_at - self.detected_at).total_seconds() if self.restored_at else None


@dataclass(slots=True)
class _State:
    window: str | None = None
    mode: str = "primary"
    primary: int = 0
    fallback: int = 0
    retry_at: str | None = None
    pending_id: str | None = None
    pending_expires: str | None = None
    pending_revision: int | None = None
    pending_window: str | None = None
    pending_mode: str | None = None
    last_clock: str | None = None
    applied_revision: int | None = None
    observed_revision: int | None = None

    @property
    def used(self):
        return self.primary if self.mode == "primary" else self.fallback

    def clear_lease(self):
        self.pending_id = self.pending_expires = self.pending_revision = self.pending_window = (
            self.pending_mode
        ) = None


@dataclass(slots=True)
class _Local:
    scheduler: Scheduler
    observer: AuthenticatedPeer | None = None


def _date(value):
    return datetime.fromisoformat(value) if value else None


def _permit(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


class RecoveryController:
    """One fenced simulation authority per channel, with restart-safe lease history."""

    def __init__(
        self,
        book: PlaylistBook,
        rights: ProgrammeRights,
        *,
        release_allowed,
        machine_allowed,
        policy: RecoveryPolicy = RecoveryPolicy(),
    ):
        self.book, self.rights, self.policy = book, rights, policy
        self.release_allowed, self.machine_allowed = release_allowed, machine_allowed
        self._epoch = uuid4().hex
        self._local: dict[str, _Local] = {}
        self.book.db.executescript("""
            CREATE TABLE IF NOT EXISTS broadcast_runtime (
                channel TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS broadcast_runtime_receipts (
                operation_id TEXT PRIMARY KEY, channel TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS broadcast_observations (
                channel TEXT NOT NULL, operation_id TEXT NOT NULL, observed_at TEXT NOT NULL,
                observer TEXT NOT NULL, frames_before INTEGER NOT NULL, frames_after INTEGER NOT NULL,
                outcome TEXT NOT NULL, PRIMARY KEY(channel, operation_id, observed_at)
            );
            CREATE TABLE IF NOT EXISTS broadcast_incidents (
                channel TEXT NOT NULL, revision INTEGER NOT NULL, window TEXT NOT NULL, code TEXT NOT NULL,
                detected_at TEXT NOT NULL, restored_at TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS open_broadcast_incident
                ON broadcast_incidents(channel, revision, window, code) WHERE restored_at IS NULL;
        """)
        with self.book.db:
            self.book.db.executemany(
                "INSERT INTO broadcast_runtime VALUES (?,?,?) ON CONFLICT(channel) DO UPDATE SET owner=excluded.owner",
                (
                    (name, self._epoch, json.dumps(asdict(_State())))
                    for name in sorted(book.channels)
                ),
            )

    def _fresh_local(self, name):
        return _Local(
            Scheduler(
                (name,),
                max_attempts=32,
                receipt_allowed=lambda _: True,
                playback_allowed=lambda _: True,
                lease=timedelta(seconds=self.policy.lease_seconds),
                freshness=timedelta(seconds=self.policy.freshness_seconds),
            )
        )

    def _load(self, name):
        row = self.book.db.execute(
            "SELECT owner,payload FROM broadcast_runtime WHERE channel=?", (name,)
        ).fetchone()
        if row is None or row[0] != self._epoch:
            raise PermissionError("broadcast runtime is not the current channel authority")
        return _State(**json.loads(row[1]))

    @contextmanager
    def _edit(self, name, now):
        with self.book.db:
            self.book.db.execute("BEGIN IMMEDIATE")
            state = self._load(name)
            if state.last_clock is not None and now < _date(state.last_clock):
                raise ContractError("broadcast clock moved backwards")
            local = deepcopy(self._local[name]) if name in self._local else self._fresh_local(name)
            yield state, local
            self.book.db.execute(
                "UPDATE broadcast_runtime SET payload=? WHERE channel=? AND owner=?",
                (json.dumps(asdict(state)), name, self._epoch),
            )
        self._local[name] = local

    def _incident(self, name, accepted, state, code, now):
        self._record_incident(
            name, accepted.playlist.revision, state.window or "no-window", code, now
        )

    def _record_incident(self, name, revision, window, code, now):
        self.book.db.execute(
            "INSERT OR IGNORE INTO broadcast_incidents(channel,revision,window,code,detected_at) VALUES (?,?,?,?,?)",
            (name, revision, window, code, now.isoformat()),
        )

    def incidents(self, name):
        if name not in self.book.channels:
            raise ContractError("unconfigured channel")
        return tuple(
            Incident(channel, revision, key, code, _date(detected), _date(restored))
            for channel, revision, key, code, detected, restored in self.book.db.execute(
                "SELECT * FROM broadcast_incidents WHERE channel=? ORDER BY rowid", (name,)
            )
        )

    @staticmethod
    def _window_id(accepted, window):
        return (
            f"{accepted.playlist.revision}/{window.starts_at.isoformat()}"
            if accepted and window
            else None
        )

    def _programme(self, name, now):
        accepted = self.book.head(name)
        if accepted is None:
            return None, None
        return accepted, next(
            (
                window
                for window in accepted.playlist.windows()
                if window.starts_at <= now < window.ends_at
            ),
            None,
        )

    def _choice(self, accepted: AcceptedPlaylist, window: Window, mode, now):
        playlist = accepted.playlist
        if mode == "primary":
            selected = window
        else:
            fallback = playlist.fallback
            if fallback is None or not fallback.starts_at <= now < fallback.ends_at:
                return None
            selected = Window(
                max(fallback.starts_at, window.starts_at),
                min(fallback.ends_at, window.ends_at),
                fallback,
            )
        row = selected.programme
        if row is None or not self.rights.permits(
            row.asset, playlist.channel, now, selected.ends_at
        ):
            return None
        return selected.slot(playlist.channel, playlist.digest)

    def _context(self, name, now, state):
        accepted, window = self._programme(name, now)
        valid = (
            accepted is not None
            and window is not None
            and window.programme is not None
            and self._window_id(accepted, window) == state.window
            and _permit(self.release_allowed, accepted, now)
        )
        return accepted, self._choice(accepted, window, state.mode, now) if valid else None

    @staticmethod
    def _label(accepted, state, slot):
        return f"r{accepted.playlist.revision}/{state.mode}/{slot.slot_id}"

    def _matches(self, operation, accepted, state, slot):
        return (
            operation is not None
            and slot is not None
            and (
                operation.revision == self._label(accepted, state, slot)
                and operation.channel == slot.channel
                and operation.slot_id == slot.slot_id
                and operation.asset_id == slot.asset_id
            )
        )

    def _view(self, name, state, local, now):
        accepted, slot = self._context(name, now, state)
        desired = accepted.playlist.revision if accepted else None
        observation = Observation.UNKNOWN
        if local is not None and slot is not None:
            channel = local.scheduler.channels[name]
            if channel.applied is not None and self._matches(
                channel.applied.operation, accepted, state, slot
            ):
                observation = local.scheduler.status(name, now)
                if observation is Observation.LIVE and (
                    local.observer is None
                    or not self._machine(local.observer, Action.ATTEST_PLAYBACK, name, now)
                ):
                    observation = Observation.UNKNOWN
            elif self._matches(channel.pending, accepted, state, slot):
                observation = Observation.STARTING
        return ChannelView(
            name, desired, state.applied_revision, state.observed_revision, observation, state.mode
        )

    def status(self, name, now):
        now = utc(now)
        with self.book.db:
            self.book.db.execute("BEGIN")
            state = self._load(name)
            return self._view(name, state, self._local.get(name), now)

    def _machine(self, peer, action, name, now):
        # Authentication and role mapping remain with the owner-controlled adapter.
        return (
            isinstance(peer, AuthenticatedPeer)
            and peer.issued_at <= now < peer.expires_at
            and _permit(self.machine_allowed, peer, action, name, now)
        )

    def _backoff(self, name, state, now):
        key = f"{name}/{state.window}/{state.mode}/{state.used}".encode()
        jitter = int.from_bytes(sha256(key).digest()[:2]) % 251
        delay = min(
            self.policy.max_backoff_seconds * 1000, (2 ** min(state.used, 6)) * 1000 + jitter
        )
        state.retry_at = (now + timedelta(milliseconds=delay)).isoformat()

    def _failure(self, name, accepted, state, code, now):
        self._incident(name, accepted, state, code, now)
        self._backoff(name, state, now)

    def _select_mode(self, name, accepted, window, state, now):
        slot = self._choice(accepted, window, state.mode, now)
        if slot is None and state.mode == "primary":
            self._incident(name, accepted, state, "RIGHTS_WITHDRAWN", now)
            state.mode = "fallback"
            state.retry_at = None
            slot = self._choice(accepted, window, "fallback", now)
        return slot

    def _stage(self, accepted, state, local, slot):
        local.scheduler.stage(Schedule(self._label(accepted, state, slot), (slot,)))

    def tick(self, name, now):
        now = utc(now)
        with self._edit(name, now) as (state, local):
            state.last_clock = now.isoformat()
            decision, operation = self._tick(name, now, state, local)
            return Tick(decision, self._view(name, state, local, now), operation)

    def _tick(self, name, now, state, local):
        accepted, window = self._programme(name, now)
        key = self._window_id(accepted, window)
        if state.window != key:
            state.window, state.mode = key, "primary"
            state.primary, state.fallback, state.retry_at = 0, 0, None
        if accepted is None or window is None or window.programme is None:
            self._expire_lease(name, state, local, now)
            return "NO_SCHEDULED_ASSET", None
        if not _permit(self.release_allowed, accepted, now):
            self._incident(name, accepted, state, "RELEASE_UNAVAILABLE", now)
            local.scheduler.stage(Schedule(f"held/{accepted.playlist.revision}", ()))
            local.observer = None
            return "WITHHOLD_RELEASE", None

        slot = self._select_mode(name, accepted, window, state, now)
        self._expire_lease(name, state, local, now)
        if state.pending_id is not None:
            pending = local.scheduler.pending_operation(name)
            return (
                "IN_FLIGHT"
                if pending is not None and self._matches(pending, accepted, state, slot)
                else "WAIT_FOR_LEASE_EXPIRY"
            ), None

        if slot is None:
            self._incident(name, accepted, state, "FALLBACK_UNAVAILABLE", now)
            return "STOP_PROPOSED", None

        self._stage(accepted, state, local, slot)
        channel = local.scheduler.channels[name]
        if channel.applied is not None and self._matches(
            channel.applied.operation, accepted, state, slot
        ):
            status = self._view(name, state, local, now).observation
            after_start = now - channel.applied.completed_at >= timedelta(
                seconds=self.policy.startup_seconds
            )
            if status is Observation.LIVE:
                return "OBSERVED_PLAYBACK", None
            if status is Observation.STARTING and not after_start:
                return "AWAIT_PLAYBACK", None
            code = (
                "PLAYBACK_FROZEN"
                if status is Observation.DEGRADED and channel.playback and channel.playback.playable
                else "PLAYBACK_UNCONFIRMED"
                if status is Observation.STARTING
                else "PLAYBACK_UNAVAILABLE"
            )
            self._failure(name, accepted, state, code, now)
            # Drop the active proof. The durable receipt stays in the ledger.
            channel.applied = None
            channel.playback = None
            local.observer = None

        if state.mode == "primary" and state.primary >= self.policy.primary_attempts:
            self._incident(name, accepted, state, "PRIMARY_BUDGET_EXHAUSTED", now)
            state.mode, state.retry_at = "fallback", None
            slot = self._choice(accepted, window, state.mode, now)
            if slot is None:
                self._incident(name, accepted, state, "FALLBACK_UNAVAILABLE", now)
                return "STOP_PROPOSED", None
            self._stage(accepted, state, local, slot)
        if state.mode == "fallback" and state.fallback >= self.policy.fallback_attempts:
            self._incident(name, accepted, state, "FALLBACK_BUDGET_EXHAUSTED", now)
            return "OPERATOR_REVIEW", None
        if state.retry_at is not None and now < _date(state.retry_at):
            return "BACKOFF", None
        decision = local.scheduler.tick(name, now)
        if decision != "PROPOSE_APPLY":
            return decision, None
        operation = local.scheduler.pending_operation(name)
        state.pending_id, state.pending_expires = (
            operation.operation_id,
            operation.expires_at.isoformat(),
        )
        state.pending_revision, state.pending_window, state.pending_mode = (
            accepted.playlist.revision,
            state.window,
            state.mode,
        )
        if state.mode == "primary":
            state.primary += 1
        else:
            state.fallback += 1
        return ("PROPOSE_FAILOVER" if state.mode == "fallback" else decision), operation

    def _expire_lease(self, name, state, local, now):
        if state.pending_id is None or now < _date(state.pending_expires):
            return
        self._record_incident(
            name, state.pending_revision, state.pending_window, "APPLY_LEASE_EXPIRED", now
        )
        if state.pending_window == state.window and state.pending_mode == state.mode:
            self._backoff(name, state, now)
        state.clear_lease()
        if local.scheduler.pending_operation(name) is not None:
            local.scheduler.tick(name, now)

    def acknowledge(self, receipt: ApplyReceipt, peer: AuthenticatedPeer, now):
        now = utc(now)
        name = receipt.operation.channel
        if (
            not self._machine(peer, Action.ATTEST_INSTALLATION, name, now)
            or peer.principal != receipt.applier_id
        ):
            return AckStatus.DENIED
        with self._edit(name, now) as (state, local):
            if not self._machine(peer, Action.ATTEST_INSTALLATION, name, now):
                return AckStatus.DENIED
            payload = json.dumps(receipt.to_wire(), sort_keys=True)
            prior = self.book.db.execute(
                "SELECT payload FROM broadcast_runtime_receipts WHERE operation_id=?",
                (receipt.operation.operation_id,),
            ).fetchone()
            if prior is not None:
                return AckStatus.DUPLICATE if prior[0] == payload else AckStatus.STALE
            accepted, slot = self._context(name, now, state)
            if (
                not self._matches(receipt.operation, accepted, state, slot)
                or state.pending_id != receipt.operation.operation_id
            ):
                return AckStatus.STALE
            outcome = local.scheduler.acknowledge(receipt, now)
            if outcome in (AckStatus.APPLIED, AckStatus.FAILED):
                self.book.db.execute(
                    "INSERT INTO broadcast_runtime_receipts VALUES (?,?,?)",
                    (receipt.operation.operation_id, name, payload),
                )
                state.last_clock = now.isoformat()
                state.clear_lease()
                if outcome is AckStatus.APPLIED:
                    state.applied_revision = accepted.playlist.revision
                    local.observer = None
                else:
                    self._failure(name, accepted, state, "APPLY_FAILED", now)
            return outcome

    def observe(self, report: PlaybackReport, peer: AuthenticatedPeer, now):
        now = utc(now)
        name = report.operation.channel
        if (
            not self._machine(peer, Action.ATTEST_PLAYBACK, name, now)
            or peer.principal != report.observer_id
        ):
            return False
        with self._edit(name, now) as (state, local):
            if not self._machine(peer, Action.ATTEST_PLAYBACK, name, now):
                return False
            accepted, slot = self._context(name, now, state)
            if not self._matches(
                report.operation, accepted, state, slot
            ) or not local.scheduler.observe(report, now):
                return False
            state.last_clock = now.isoformat()
            state.observed_revision = accepted.playlist.revision
            local.observer = peer
            status = self._view(name, state, local, now).observation
            self.book.db.execute(
                "INSERT INTO broadcast_observations VALUES (?,?,?,?,?,?,?)",
                (
                    name,
                    report.operation.operation_id,
                    report.observed_at.isoformat(),
                    report.observer_id,
                    report.frames_before,
                    report.frames_after,
                    status,
                ),
            )
            if status is Observation.LIVE:
                self.book.db.execute(
                    "UPDATE broadcast_incidents SET restored_at=? WHERE channel=? AND restored_at IS NULL",
                    (now.isoformat(), name),
                )
            return True
