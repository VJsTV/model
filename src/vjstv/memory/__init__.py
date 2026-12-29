"""Append-only reviewed engineering memory with evidence revalidation."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import re
import sqlite3
from typing import Callable

from ..contracts import EvidenceRef, Visibility, opaque_id
from ..index import EvidenceIndex

_SHA = re.compile(r"[0-9a-f]{64}")
KINDS = frozenset({"claim", "decision", "repair"})


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EvidencePin:
    evidence_id: str
    revision: str
    content_digest: str

    def __post_init__(self):
        opaque_id(self.evidence_id, "evidence_id")
        opaque_id(self.revision, "revision")
        if not isinstance(self.content_digest, str) or not _SHA.fullmatch(self.content_digest):
            raise ValueError("invalid evidence digest")


@dataclass(frozen=True)
class Record:
    record_id: str
    scope: str
    kind: str
    statement: str
    pins: tuple[EvidencePin, ...]
    reviewer: str
    valid_until: datetime
    supersedes: str | None = None
    patch_digest: str | None = None
    test_outcome: str | None = None

    def __post_init__(self):
        for value in (self.record_id, self.scope, self.reviewer):
            opaque_id(value, "record identifier")
        if self.kind not in KINDS or not isinstance(self.statement, str) or not self.statement.strip() or len(self.statement) > 2000:
            raise ValueError("invalid statement")
        if (not isinstance(self.pins, tuple) or not 1 <= len(self.pins) <= 16
                or any(not isinstance(p, EvidencePin) for p in self.pins)
                or len({p.evidence_id for p in self.pins}) != len(self.pins)):
            raise ValueError("invalid evidence pins")
        if not isinstance(self.valid_until, datetime) or self.valid_until.utcoffset() is None:
            raise ValueError("timezone-aware expiry required")
        if self.supersedes is not None:
            opaque_id(self.supersedes, "supersedes")
        if self.kind == "repair":
            if (not isinstance(self.patch_digest, str) or not _SHA.fullmatch(self.patch_digest)
                    or self.test_outcome not in {"passed", "failed"}):
                raise ValueError("repair needs patch digest and test outcome")
        elif self.patch_digest is not None or self.test_outcome is not None:
            raise ValueError("repair fields only allowed on repairs")


@dataclass(frozen=True)
class Recall:
    records: tuple[Record, ...]
    reason: str


class EngineeringMemory:
    """Only operator-reviewed public synthetic records may enter this store."""

    def __init__(self, index: EvidenceIndex, authorized: Callable[[EvidenceRef], bool],
                 reviewer_authorized: Callable[[str], bool], path: str = ":memory:"):
        self.index = index
        self.authorized = authorized
        self.reviewer_authorized = reviewer_authorized
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS memory (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
            supersedes TEXT UNIQUE, payload TEXT NOT NULL)""")

    def close(self):
        self.db.close()

    def _valid(self, record, now):
        if record.valid_until <= now or self.reviewer_authorized(record.reviewer) is not True:
            return False
        quoted = False
        for pin in record.pins:
            entry = self.index.lookup(pin.evidence_id)
            if entry is None:
                return False
            ref, text = entry
            if (ref.source_revision != pin.revision or digest(text) != pin.content_digest
                    or ref.classification is not Visibility.PUBLIC or not ref.reviewed
                    or self.authorized(ref) is not True):
                return False
            # Initial extractive memory: arbitrary generated statements are not admitted.
            quoted = quoted or record.statement in text
        return quoted

    @staticmethod
    def _decode(payload):
        raw = json.loads(payload)
        raw["pins"] = tuple(EvidencePin(**pin) for pin in raw["pins"])
        raw["valid_until"] = datetime.fromisoformat(raw["valid_until"])
        return Record(**raw)

    @staticmethod
    def _clock(now):
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ValueError("timezone-aware clock required")

    def append(self, record: Record, now: datetime) -> bool:
        self._clock(now)
        if not self._valid(record, now):
            raise PermissionError("record lacks current reviewed evidence")
        raw = asdict(record)
        raw["valid_until"] = record.valid_until.isoformat()
        payload = json.dumps(raw, sort_keys=True, separators=(",", ":"))
        # Reserve the write transaction before looking up supersession state.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            existing = self.db.execute("SELECT payload FROM memory WHERE id=?", (record.record_id,)).fetchone()
            if existing is not None:
                if existing[0] != payload:
                    raise ValueError("record ID collision")
                self.db.commit()
                return False
            if record.supersedes:
                old = self.db.execute("SELECT scope, kind FROM memory WHERE id=?", (record.supersedes,)).fetchone()
                if old != (record.scope, record.kind):
                    raise ValueError("supersession must refer to existing same-scope record")
                if self.db.execute("SELECT 1 FROM memory WHERE supersedes=?", (record.supersedes,)).fetchone():
                    raise ValueError("record already superseded")
            self.db.execute("INSERT INTO memory VALUES (?, ?, ?, ?, ?)",
                            (record.record_id, record.scope, record.kind, record.supersedes, payload))
            self.db.commit()
            return True
        except BaseException:
            self.db.rollback()
            raise

    def recall(self, scope: str, kind: str, now: datetime) -> Recall:
        self._clock(now)
        opaque_id(scope, "scope")
        if kind not in KINDS:
            raise ValueError("invalid kind")
        rows = self.db.execute("""SELECT m.payload FROM memory m WHERE m.scope=? AND m.kind=?
            AND NOT EXISTS (SELECT 1 FROM memory newer WHERE newer.supersedes=m.id)
            ORDER BY m.id""", (scope, kind))
        records = []
        try:
            for (payload,) in rows:
                record = self._decode(payload)
                if self._valid(record, now) and (record.kind != "repair" or record.test_outcome == "passed"):
                    records.append(record)
        except Exception:
            return Recall((), "validation_error")
        if not records:
            return Recall((), "no_current_reviewed_record")
        if len({r.statement for r in records}) != 1:
            return Recall((), "conflicting_records")
        return Recall(tuple(records), "reviewed_evidence")
