"""Reviewed memory records and redacted repair receipts."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import re

from ..contracts import opaque_id

SHA = re.compile(r"[0-9a-f]{64}")
KINDS = frozenset({"claim", "decision", "repair"})
_ASSERTIONS = frozenset({"verified_source", "observed_runtime", "proposed", "historical"})
_OUTCOMES = frozenset({"passed", "failed"})


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha(value: str | None, label: str) -> None:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError(f"invalid {label} digest")


def _text(value: object, maximum: int, label: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\0" in value:
        raise ValueError(f"invalid {label}")


def require_clock(now: datetime) -> None:
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("timezone-aware clock required")


@dataclass(frozen=True, slots=True)
class EvidencePin:
    evidence_id: str
    revision: str
    content_digest: str
    locator: str | None = None

    def __post_init__(self) -> None:
        opaque_id(self.evidence_id, "evidence_id")
        opaque_id(self.revision, "revision")
        _sha(self.content_digest, "evidence")
        if self.locator is not None:
            _text(self.locator, 512, "evidence locator")


@dataclass(frozen=True, slots=True)
class TrialReceipt:
    receipt_id: str
    fixture_digest: str
    source_revision: str
    patch_digest: str | None
    outcome: str

    def __post_init__(self) -> None:
        opaque_id(self.receipt_id, "test receipt")
        opaque_id(self.source_revision, "test source revision")
        _sha(self.fixture_digest, "test fixture")
        if self.patch_digest is not None:
            _sha(self.patch_digest, "test patch")
        if self.outcome not in _OUTCOMES:
            raise ValueError("invalid test receipt outcome")


@dataclass(frozen=True, slots=True)
class RepairDetails:
    symptom: str
    cause: str
    expected_behavior: str
    before: TrialReceipt
    after: TrialReceipt

    def __post_init__(self) -> None:
        for field in (self.symptom, self.cause, self.expected_behavior):
            _text(field, 500, "repair details")
        if (not isinstance(self.before, TrialReceipt) or not isinstance(self.after, TrialReceipt)
                or self.before.outcome != "failed" or self.before.patch_digest is not None
                or self.before.fixture_digest != self.after.fixture_digest
                or self.before.source_revision != self.after.source_revision
                or self.before.receipt_id == self.after.receipt_id):
            raise ValueError("repair requires independent before and after trials on the same baseline fixture")


@dataclass(frozen=True, slots=True)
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
    assertion: str | None = None
    topic: str | None = None
    valid_from: datetime | None = None
    author: str | None = None
    review_receipt: str | None = None
    runtime_receipt: str | None = None
    repair: RepairDetails | None = None

    def __post_init__(self) -> None:
        for value in (self.record_id, self.scope, self.reviewer):
            opaque_id(value, "record identifier")
        if self.kind not in KINDS:
            raise ValueError("invalid record kind")
        _text(self.statement, 2000, "statement")
        if (not isinstance(self.pins, tuple) or not 1 <= len(self.pins) <= 16
                or any(not isinstance(pin, EvidencePin) for pin in self.pins)
                or len({pin.evidence_id for pin in self.pins}) != len(self.pins)):
            raise ValueError("invalid evidence pins")
        require_clock(self.valid_until)
        if self.supersedes is not None:
            opaque_id(self.supersedes, "supersedes")
        if self.kind == "repair":
            _sha(self.patch_digest, "repair patch")
            if self.test_outcome not in _OUTCOMES:
                raise ValueError("repair requires a test outcome")
        elif self.patch_digest is not None or self.test_outcome is not None or self.repair is not None:
            raise ValueError("repair fields require a repair record")
        if self.assertion is None:
            if any(value is not None for value in (self.topic, self.valid_from, self.author, self.review_receipt,
                                                    self.runtime_receipt, self.repair)):
                raise ValueError("reviewed records require an assertion type")
            if any(pin.locator is not None for pin in self.pins):
                raise ValueError("locator pins require a reviewed record")
            return
        self._validate_review()

    def _validate_review(self) -> None:
        if self.assertion not in _ASSERTIONS:
            raise ValueError("invalid assertion type")
        opaque_id(self.topic, "reviewed topic")
        opaque_id(self.author, "record author")
        opaque_id(self.review_receipt, "review receipt")
        require_clock(self.valid_from)
        if self.valid_from >= self.valid_until or self.author == self.reviewer:
            raise ValueError("invalid review interval or reviewer independence")
        if any(pin.locator is None for pin in self.pins):
            raise ValueError("reviewed records require exact evidence locators")
        if self.assertion == "observed_runtime":
            opaque_id(self.runtime_receipt, "runtime receipt")
        elif self.runtime_receipt is not None:
            raise ValueError("runtime receipt requires an observed runtime assertion")
        if self.kind == "repair":
            if (not isinstance(self.repair, RepairDetails) or self.repair.after.patch_digest != self.patch_digest
                    or self.repair.after.outcome != self.test_outcome
                    or self.repair.before.source_revision not in {pin.revision for pin in self.pins}):
                raise ValueError("repair receipts must match the pinned revision, patch digest and outcome")

    def to_wire(self) -> dict:
        raw = asdict(self)
        raw["valid_until"] = self.valid_until.isoformat()
        if self.assertion is not None:
            raw["schema_version"] = "2"
            raw["valid_from"] = self.valid_from.isoformat()
        else:
            for name in ("assertion", "topic", "valid_from", "author", "review_receipt", "runtime_receipt", "repair"):
                del raw[name]
            for pin in raw["pins"]:
                del pin["locator"]
        raw["pins"] = list(raw["pins"])
        return raw

    @classmethod
    def parse(cls, raw: dict) -> Record:
        raw = dict(raw)
        version = raw.pop("schema_version", "1")
        if version not in {"1", "2"} or (version == "2") != (raw.get("assertion") is not None):
            raise ValueError("unsupported memory record version")
        raw["pins"] = tuple(EvidencePin(**pin) for pin in raw["pins"])
        raw["valid_until"] = datetime.fromisoformat(raw["valid_until"])
        if raw.get("valid_from") is not None:
            raw["valid_from"] = datetime.fromisoformat(raw["valid_from"])
        if raw.get("repair") is not None:
            details = dict(raw["repair"])
            details["before"] = TrialReceipt(**details["before"])
            details["after"] = TrialReceipt(**details["after"])
            raw["repair"] = RepairDetails(**details)
        return cls(**raw)

    def payload(self) -> str:
        return json.dumps(self.to_wire(), sort_keys=True, separators=(",", ":"))

    def review_digest(self) -> str:
        return digest(self.payload())

    def conflict_key(self) -> tuple[str | None, str, str]:
        if self.repair is not None:
            return self.topic, self.repair.symptom, self.repair.cause
        return self.topic, "", ""
