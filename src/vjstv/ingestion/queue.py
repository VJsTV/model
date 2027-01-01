"""Private, durable admission state with fenced processing leases."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import json
import os
from pathlib import Path
import sqlite3
import stat
from uuid import uuid4

from ..contracts import ContractError
from ..release_policy import require_digest


class State(StrEnum):
    REFERENCE = "reference"
    QUEUED = "queued"
    QUARANTINE = "quarantine"
    VALIDATING = "validating"
    PROCESSING = "processing"
    VERIFYING = "verifying"
    READY = "ready"
    HELD = "held"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REVOKED = "revoked"


_ACTIVE = (State.QUARANTINE, State.VALIDATING, State.PROCESSING, State.VERIFYING)
_ADVANCE = {
    State.QUARANTINE: State.VALIDATING,
    State.VALIDATING: State.PROCESSING,
    State.PROCESSING: State.VERIFYING,
    State.VERIFYING: State.READY,
}
_ACTIVE_SQL = "(state IN ('quarantine','validating','processing','verifying'))"
_RESERVED_SQL = "(" + _ACTIVE_SQL + " OR state='queued')"


@dataclass(frozen=True, slots=True)
class Status:
    id: str
    state: State
    attempts: int
    reason: str | None


@dataclass(frozen=True, slots=True)
class Lease:
    id: str
    token: str
    payload: dict


class JobQueue:
    def __init__(
        self, directory: Path, *, retries: int = 2, max_pending: int = 24, max_workers: int = 1
    ):
        for value, minimum, maximum in (
            (retries, 0, 3),
            (max_pending, 1, 128),
            (max_workers, 1, 8),
        ):
            if type(value) is not int or not minimum <= value <= maximum:
                raise ContractError("invalid media queue bounds")
        if max_workers > max_pending:
            raise ContractError("worker count exceeds queue capacity")
        directory = Path(directory).absolute()
        _private(directory, stat.S_ISDIR)
        self.directory = directory
        db = directory / "jobs.sqlite3"
        descriptor = os.open(db, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        os.close(descriptor)
        _private(db, stat.S_ISREG)
        self._db = sqlite3.connect(db)
        self._attempts = retries + 1
        self._max_pending = max_pending
        self._max_workers = max_workers
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, payload TEXT NOT NULL, state TEXT NOT NULL,
                reason TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                token TEXT, expiry REAL, result TEXT
            );
            CREATE TABLE IF NOT EXISTS job_events (
                n INTEGER PRIMARY KEY, job_id TEXT NOT NULL, state TEXT NOT NULL, reason TEXT
            );
            CREATE TABLE IF NOT EXISTS quarantine_stages (token TEXT PRIMARY KEY);
        """)

    def close(self):
        self._db.close()

    def _event(self, job_id, state, reason=None):
        self._db.execute(
            "INSERT INTO job_events(job_id,state,reason) VALUES (?,?,?)", (job_id, state, reason)
        )

    def submit(self, job_id, payload, state, reason=None):
        require_digest(job_id)
        if state not in (State.REFERENCE, State.QUEUED, State.HELD):
            raise ContractError("invalid job admission state")
        packed = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            existing = self._db.execute("SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone()
            if existing is not None:
                if existing[0] != packed:
                    raise ContractError("job ID conflicts with existing admission")
            else:
                if state is State.QUEUED:
                    self._check_capacity()
                self._db.execute(
                    "INSERT INTO jobs(id,payload,state,reason) VALUES (?,?,?,?)",
                    (job_id, packed, state, reason),
                )
                self._event(job_id, state, reason)
        return self.status(job_id)

    def _check_capacity(self):
        count = self._db.execute(f"SELECT count(*) FROM jobs WHERE {_RESERVED_SQL}").fetchone()[0]
        if count >= self._max_pending:
            raise ContractError("media processing queue is full")

    def retry_hold(self, job_id):
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._check_capacity()
            updated = self._db.execute(
                "UPDATE jobs SET state='queued',reason=NULL,result=NULL WHERE id=? AND state='held' AND attempts<?",
                (job_id, self._attempts),
            )
            if updated.rowcount:
                self._event(job_id, State.QUEUED, "hold_cleared")
        return self.status(job_id)

    def lease(self, now, seconds):
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            now = now() if callable(now) else now
            expired = self._db.execute(
                f"SELECT id,attempts FROM jobs WHERE {_ACTIVE_SQL} AND expiry<=?", (now,)
            ).fetchall()
            for job_id, attempts in expired:
                state = State.QUEUED if attempts < self._attempts else State.FAILED
                self._db.execute(
                    "UPDATE jobs SET state=?,reason='lease_expired',token=NULL,expiry=NULL WHERE id=?",
                    (state, job_id),
                )
                self._event(job_id, state, "lease_expired")
            if (
                self._db.execute(f"SELECT count(*) FROM jobs WHERE {_ACTIVE_SQL}").fetchone()[0]
                >= self._max_workers
            ):
                return None
            row = self._db.execute(
                "SELECT id,payload FROM jobs WHERE state='queued' ORDER BY rowid LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            self._db.execute(
                "UPDATE jobs SET state='quarantine',reason=NULL,token=?,expiry=?,attempts=attempts+1 WHERE id=?",
                (token, now + seconds, row[0]),
            )
            self._event(row[0], State.QUARANTINE)
            self._db.execute("INSERT INTO quarantine_stages VALUES (?)", (token,))
            return Lease(row[0], token, json.loads(row[1]))

    def active(self, lease, now):
        result = self._db.execute(
            f"SELECT 1 FROM jobs WHERE {_ACTIVE_SQL} AND id=? AND token=? AND expiry>?",
            (lease.id, lease.token, now),
        ).fetchone()
        return result is not None

    def advance(self, lease, expected, target, now, *, reason=None, result=None):
        if (
            expected not in _ACTIVE
            or target
            not in (_ADVANCE[expected], State.HELD, State.REVOKED, State.CANCELLED, State.FAILED)
            or (target is State.READY and result is None)
            or (result is not None and target not in (State.READY, State.HELD))
        ):
            raise ContractError("invalid media job transition")
        active = target in _ACTIVE
        body = json.dumps(result, sort_keys=True, allow_nan=False) if result is not None else None
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            now = now() if callable(now) else now
            changed = self._db.execute(
                "UPDATE jobs SET state=?,reason=?,token=?,expiry=CASE WHEN ? THEN expiry ELSE NULL END,result=? "
                "WHERE id=? AND token=? AND state=? AND expiry>?",
                (
                    target,
                    reason,
                    lease.token if active else None,
                    active,
                    body,
                    lease.id,
                    lease.token,
                    expected,
                    now,
                ),
            ).rowcount
            if changed:
                self._event(lease.id, target, reason)
        return bool(changed)

    def cancel(self, job_id):
        return self._invalidate(job_id, State.CANCELLED, "cancel_requested", _RESERVED_SQL)

    def withdraw_result(self, job_id):
        return self._invalidate(job_id, State.REVOKED, "rights_changed", "state='ready'")

    def fail_result(self, job_id):
        return self._invalidate(job_id, State.FAILED, "output_integrity_mismatch", "state='ready'")

    def _invalidate(self, job_id, state, reason, predicate):
        require_digest(job_id)
        with self._db:
            changed = self._db.execute(
                "UPDATE jobs SET state=?,reason=?,token=NULL,expiry=NULL,result=NULL "
                f"WHERE id=? AND {predicate}",
                (state, reason, job_id),
            ).rowcount
            if changed:
                self._event(job_id, state, reason)
        return self.status(job_id)

    def status(self, job_id):
        require_digest(job_id)
        row = self._db.execute(
            "SELECT state,attempts,reason FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        return Status(job_id, State(row[0]), row[1], row[2]) if row else None

    def _read(self, job_id):
        require_digest(job_id)
        row = self._db.execute(
            "SELECT payload,state,result FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        return (
            (json.loads(row[0]), State(row[1]), json.loads(row[2]) if row[2] else None)
            if row
            else None
        )

    def history(self, job_id):
        require_digest(job_id)
        return tuple(
            self._db.execute(
                "SELECT state,reason FROM job_events WHERE job_id=? ORDER BY n", (job_id,)
            )
        )

    def orphaned_stages(self, now):
        return tuple(
            self._db.execute(
                f"SELECT token FROM quarantine_stages WHERE NOT EXISTS (SELECT 1 FROM jobs "
                f"WHERE jobs.token=quarantine_stages.token AND {_ACTIVE_SQL} AND expiry>?)",
                (now,),
            )
        )

    def forget_stage(self, token):
        with self._db:
            self._db.execute("DELETE FROM quarantine_stages WHERE token=?", (token,))


def _private(path, type_check):
    info = path.lstat()
    if not type_check(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("private media job storage required")
