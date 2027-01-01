"""Append-only engineering memory with live evidence and withdrawal checks."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import json
from os import PathLike
import sqlite3

from ..contracts import EvidenceRef, Visibility, opaque_id
from ..index import EvidenceLookup
from .records import KINDS, EvidencePin, Record, RepairDetails, TrialReceipt, digest, require_clock
from .revocation import EMPTY_CHECKPOINT, Revocation, RevocationCheckpoint, RevocationLog

__all__ = [
    "EMPTY_CHECKPOINT", "Conflict", "EngineeringMemory", "EvidencePin", "HistoricalRecord", "Recall",
    "Record", "RepairDetails", "RepairHints", "Revocation", "RevocationCheckpoint", "RevocationLog", "TrialReceipt", "digest",
]


@dataclass(frozen=True, slots=True)
class Conflict:
    topic: str | None
    alternatives: tuple[Record, ...]


@dataclass(frozen=True, slots=True)
class Recall:
    records: tuple[Record, ...]
    reason: str
    conflicts: tuple[Conflict, ...] = ()


@dataclass(frozen=True, slots=True)
class HistoricalRecord:
    record: Record
    status: str


@dataclass(frozen=True, slots=True)
class RepairHints:
    examples: tuple[HistoricalRecord, ...]
    ambiguous_causes: tuple[str, ...] = ()


class EngineeringMemory:
    """Store reviewed synthetic engineering records and query with current policy."""

    def __init__(self, index: EvidenceLookup, authorized: Callable[[EvidenceRef], bool],
                 reviewer_authorized: Callable[[str], bool], path: str | PathLike = ":memory:", *,
                 revocations: RevocationLog | None = None,
                 review_verified: Callable[[str, str, str], bool] | None = None,
                 test_verified: Callable[[TrialReceipt], bool] | None = None,
                 runtime_verified: Callable[[str, tuple[EvidencePin, ...]], bool] | None = None):
        self.index = index
        self.authorized = authorized
        self.reviewer_authorized = reviewer_authorized
        self.revocations = revocations
        self.review_verified = review_verified
        self.test_verified = test_verified
        self.runtime_verified = runtime_verified
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS memory (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
            supersedes TEXT UNIQUE, payload TEXT NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS memory_scope ON memory(scope, kind, id)")

    def close(self) -> None:
        self.db.close()

    def _withdrawn(self) -> frozenset[tuple[str, str]]:
        return self.revocations.denied() if self.revocations else frozenset()

    def _verified(self, record: Record, withdrawn: frozenset[tuple[str, str]]) -> bool:
        if (("record", record.record_id) in withdrawn or ("reviewer", record.reviewer) in withdrawn
                or self.reviewer_authorized(record.reviewer) is not True):
            return False
        if record.assertion is None:
            return self.revocations is None
        if (self.revocations is None or self.review_verified is None
                or ("receipt", record.review_receipt) in withdrawn
                or self.review_verified(record.reviewer, record.review_receipt, record.review_digest()) is not True):
            return False
        if record.assertion == "observed_runtime":
            if (self.runtime_verified is None or ("receipt", record.runtime_receipt) in withdrawn
                    or self.runtime_verified(record.runtime_receipt, record.pins) is not True):
                return False
        if record.repair is not None:
            return self.test_verified is not None and all(
                ("receipt", receipt.receipt_id) not in withdrawn and self.test_verified(receipt) is True
                for receipt in (record.repair.before, record.repair.after)
            )
        return True

    def _admitted(self, record: Record, withdrawn: frozenset[tuple[str, str]], *, historical: bool) -> bool:
        if not self._verified(record, withdrawn):
            return False
        past = getattr(self.index, "lookup_historical", None) if historical else None
        live = self.index.lookup
        if record.assertion == "verified_source":
            live = getattr(self.index, "lookup_source", live)
        quoted = False
        for pin in record.pins:
            if ("evidence", pin.evidence_id) in withdrawn:
                return False
            entry = past(pin.evidence_id, pin.revision) if past is not None else live(pin.evidence_id)
            if entry is None:
                return False
            ref, text = entry
            if (ref.evidence_id != pin.evidence_id or ref.source_revision != pin.revision
                    or (pin.locator is not None and ref.locator != pin.locator)
                    or ref.classification is not Visibility.PUBLIC or not ref.reviewed
                    or self.authorized(ref) is not True or digest(text) != pin.content_digest):
                return False
            quoted = quoted or record.statement in text
        return quoted

    @staticmethod
    def _active(record: Record, now: datetime) -> bool:
        return (record.valid_until > now and (record.valid_from is None or record.valid_from <= now)
                and record.assertion not in {"proposed", "historical"}
                and record.test_outcome != "failed")

    def append(self, record: Record, now: datetime) -> bool:
        require_clock(now)
        if record.valid_until <= now or (record.valid_from is not None and now < record.valid_from):
            raise PermissionError("record is outside its review interval")
        withdrawn = self._withdrawn()
        if not self._admitted(record, withdrawn, historical=record.assertion == "historical"):
            raise PermissionError("record lacks current reviewed evidence")
        payload = record.payload()
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            existing = self.db.execute("SELECT payload FROM memory WHERE id=?", (record.record_id,)).fetchone()
            if existing is not None:
                if Record.parse(json.loads(existing[0])) != record:
                    raise ValueError("record ID collision")
                return False
            if record.supersedes:
                previous = self.db.execute("SELECT payload FROM memory WHERE id=?", (record.supersedes,)).fetchone()
                if previous is None:
                    raise ValueError("supersession must refer to an existing record")
                old = Record.parse(json.loads(previous[0]))
                if (old.scope != record.scope or old.kind != record.kind
                        or old.conflict_key() != record.conflict_key()):
                    raise ValueError("supersession must use the same scope, kind and topic")
                if not self._active(record, now):
                    raise ValueError("supersession requires a current reviewed assertion")
                if self.db.execute("SELECT 1 FROM memory WHERE supersedes=?", (record.supersedes,)).fetchone():
                    raise ValueError("record already superseded")
            if self._withdrawn() != withdrawn:
                raise PermissionError("withdrawal authority changed during append")
            self.db.execute("INSERT INTO memory VALUES (?, ?, ?, ?, ?)",
                            (record.record_id, record.scope, record.kind, record.supersedes, payload))
            return True

    @staticmethod
    def _query(scope: str, kind: str, now: datetime, topic: str | None) -> None:
        require_clock(now)
        opaque_id(scope, "scope")
        if kind not in KINDS:
            raise ValueError("invalid kind")
        if topic is not None:
            opaque_id(topic, "topic")

    def recall(self, scope: str, kind: str, now: datetime, *, topic: str | None = None) -> Recall:
        self._query(scope, kind, now, topic)
        try:
            withdrawn = self._withdrawn()
            rows = self.db.execute("""SELECT m.payload FROM memory m WHERE m.scope=? AND m.kind=?
                AND NOT EXISTS (SELECT 1 FROM memory newer WHERE newer.supersedes=m.id)
                ORDER BY m.id""", (scope, kind))
            groups = defaultdict(list)
            for (payload,) in rows:
                record = Record.parse(json.loads(payload))
                if ((topic is None or record.topic == topic) and self._active(record, now)
                        and self._admitted(record, withdrawn, historical=False)):
                    groups[record.conflict_key()].append(record)
            if self._withdrawn() != withdrawn:
                return Recall((), "validation_error")
        except Exception:
            return Recall((), "validation_error")
        records = []
        conflicts = []
        for (group_topic, _, _), alternatives in groups.items():
            if len({record.statement for record in alternatives}) > 1:
                conflicts.append(Conflict(group_topic, tuple(alternatives)))
            else:
                records.extend(alternatives)
        if conflicts:
            return Recall((), "conflicting_records", tuple(conflicts))
        if not records:
            return Recall((), "no_current_reviewed_record")
        return Recall(tuple(records), "reviewed_evidence")

    def history(self, scope: str, kind: str, now: datetime, *, topic: str | None = None) -> tuple[HistoricalRecord, ...]:
        """Read reviewed archival records with explicit status and the live admission policy."""
        self._query(scope, kind, now, topic)
        if self.revocations is None:
            return ()
        try:
            withdrawn = self._withdrawn()
            rows = self.db.execute("""SELECT m.payload,
                    EXISTS (SELECT 1 FROM memory newer WHERE newer.supersedes=m.id)
                FROM memory m WHERE m.scope=? AND m.kind=? ORDER BY m.id""", (scope, kind))
            records = []
            for payload, superseded in rows:
                record = Record.parse(json.loads(payload))
                if (record.assertion is None or (topic is not None and record.topic != topic)
                        or record.valid_from > now or not self._admitted(record, withdrawn, historical=True)):
                    continue
                if superseded:
                    status = "superseded"
                elif record.test_outcome == "failed":
                    status = "failed_repair"
                elif record.assertion in {"proposed", "historical"}:
                    status = record.assertion
                elif record.valid_until <= now:
                    status = "expired_review"
                elif self._admitted(record, withdrawn, historical=False):
                    status = "current"
                else:
                    status = "past_source"
                records.append(HistoricalRecord(record, status))
            return tuple(records) if self._withdrawn() == withdrawn else ()
        except Exception:
            return ()


    def repair_hints(self, scope: str, symptom: str, now: datetime, *,
                     topic: str | None = None, limit: int = 10) -> RepairHints:
        """Suggest previously verified repairs as examples to reproduce and review."""
        if (not isinstance(symptom, str) or not symptom.strip() or len(symptom) > 500 or "\0" in symptom
                or type(limit) is not int or not 1 <= limit <= 20):
            raise ValueError("a bounded symptom and repair hint limit are required")
        normalized = " ".join(symptom.casefold().split())
        groups = defaultdict(list)
        for entry in self.history(scope, "repair", now, topic=topic):
            trial = entry.record.repair
            if (entry.status in {"current", "past_source"} and entry.record.test_outcome == "passed"
                    and trial is not None and " ".join(trial.symptom.casefold().split()) == normalized):
                groups[entry.record.topic, trial.cause, trial.before.source_revision].append(entry)
        examples, ambiguous = [], set()
        for (_, cause, _), matches in groups.items():
            decisions = {(item.record.statement, item.record.repair.expected_behavior) for item in matches}
            if len(decisions) != 1:
                ambiguous.add(cause)
            else:
                examples.extend(matches)
        examples.sort(key=lambda entry: (entry.status != "current", -entry.record.valid_from.timestamp(),
                                         entry.record.record_id))
        return RepairHints(tuple(examples[:limit]), tuple(sorted(ambiguous)))
