"""Typed, versioned data contracts with conservative input validation."""
from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from enum import Enum
import re
from typing import Any

VERSION = "1"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")


class ContractError(ValueError):
    """The caller supplied an incompatible or unsafe contract."""


def require_version(value: str) -> None:
    if not isinstance(value, str) or value != VERSION:
        raise ContractError("unsupported schema version")


def opaque_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ContractError(f"invalid {name}")
    return value


def _wire_object(raw: object, required: set[str], optional: Set[str] = frozenset()) -> None:
    if not isinstance(raw, Mapping) or required - raw.keys() or raw.keys() - (required | optional):
        raise ContractError("invalid contract fields")


def _wire_array(value: object, name: str) -> tuple[Any, ...]:
    if not isinstance(value, list):
        raise ContractError(f"invalid {name}")
    return tuple(value)


class Visibility(str, Enum):
    PUBLIC = "PUBLIC"
    RESTRICTED = "RESTRICTED"
    PRIVATE = "PRIVATE"


class Decision(str, Enum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    REVIEW = "REVIEW"


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    evidence_id: str
    source_revision: str
    locator: str
    classification: Visibility
    reviewed: bool
    schema_version: str = VERSION

    def __post_init__(self) -> None:
        require_version(self.schema_version)
        opaque_id(self.evidence_id, "evidence_id")
        opaque_id(self.source_revision, "source_revision")
        if not isinstance(self.locator, str) or not self.locator or len(self.locator) > 512:
            raise ContractError("invalid locator")
        if not isinstance(self.classification, Visibility) or not isinstance(self.reviewed, bool):
            raise ContractError("invalid evidence classification")

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> EvidenceRef:
        # Older callers supplied the v1 evidence shape without a version field.
        _wire_object(raw, {"evidence_id", "source_revision", "locator", "classification", "reviewed"},
                     {"schema_version"})
        try:
            classification = Visibility(raw["classification"])
        except ValueError:
            raise ContractError("invalid evidence classification") from None
        return cls(raw["evidence_id"], raw["source_revision"], raw["locator"], classification,
                   raw["reviewed"], raw.get("schema_version", VERSION))


@dataclass(frozen=True, slots=True)
class GrantDecision:
    result: Decision
    reason: str
    grant_revision: str | None = None
    schema_version: str = VERSION

    def __post_init__(self) -> None:
        require_version(self.schema_version)
        if not isinstance(self.result, Decision) or not isinstance(self.reason, str) or not self.reason:
            raise ContractError("invalid grant decision")
        if self.grant_revision is not None:
            opaque_id(self.grant_revision, "grant_revision")

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> GrantDecision:
        _wire_object(raw, {"schema_version", "result", "reason"}, {"grant_revision"})
        try:
            result = Decision(raw["result"])
        except ValueError:
            raise ContractError("invalid grant result") from None
        return cls(result, raw["reason"], raw.get("grant_revision"), raw["schema_version"])


@dataclass(frozen=True, slots=True)
class ModelRequest:
    task: str
    trace_id: str
    evidence_ids: tuple[str, ...]
    purpose: str = "engineering_answer"
    schema_version: str = VERSION

    def __post_init__(self) -> None:
        require_version(self.schema_version)
        opaque_id(self.trace_id, "trace_id")
        if self.purpose != "engineering_answer":
            raise ContractError("capability not approved")
        if not isinstance(self.task, str) or not 1 <= len(self.task) <= 2000:
            raise ContractError("invalid task")
        if not isinstance(self.evidence_ids, tuple) or len(self.evidence_ids) > 16:
            raise ContractError("invalid evidence_ids")
        for item in self.evidence_ids:
            opaque_id(item, "evidence_id")

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> ModelRequest:
        _wire_object(raw, {"schema_version", "task", "trace_id", "evidence_ids"}, {"purpose"})
        return cls(raw["task"], raw["trace_id"], _wire_array(raw["evidence_ids"], "evidence_ids"),
                   raw.get("purpose", "engineering_answer"), raw["schema_version"])


@dataclass(frozen=True, slots=True)
class ModelResult:
    trace_id: str
    answer: str
    citations: tuple[str, ...]
    abstained: bool
    provider: str = "fixture-only"
    schema_version: str = VERSION

    def __post_init__(self) -> None:
        require_version(self.schema_version)
        opaque_id(self.trace_id, "trace_id")
        if not isinstance(self.answer, str) or not isinstance(self.abstained, bool):
            raise ContractError("invalid model result")
        if not isinstance(self.provider, str) or not self.provider:
            raise ContractError("invalid provider")
        if not isinstance(self.citations, tuple):
            raise ContractError("invalid citations")
        for cite in self.citations:
            opaque_id(cite, "citation")
        if self.abstained and self.citations:
            raise ContractError("abstention must not include citations")
        if not self.abstained and not self.citations:
            raise ContractError("grounded answer requires citations")

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> ModelResult:
        _wire_object(raw, {"schema_version", "trace_id", "answer", "citations", "abstained"}, {"provider"})
        return cls(raw["trace_id"], raw["answer"], _wire_array(raw["citations"], "citations"),
                   raw["abstained"], raw.get("provider", "fixture-only"), raw["schema_version"])


class TraceOutcome(str, Enum):
    GROUNDED = "grounded"
    EVIDENCE_DENIED = "evidence_denied"


@dataclass(frozen=True, slots=True)
class SourceRef:
    evidence_id: str
    source_revision: str

    def __post_init__(self) -> None:
        opaque_id(self.evidence_id, "evidence_id")
        opaque_id(self.source_revision, "source_revision")

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> SourceRef:
        _wire_object(raw, {"evidence_id", "source_revision"})
        return cls(raw["evidence_id"], raw["source_revision"])


@dataclass(frozen=True, slots=True)
class Trace:
    trace_id: str
    provider: str
    outcome: TraceOutcome
    sources: tuple[SourceRef, ...]
    schema_version: str = VERSION

    def __post_init__(self) -> None:
        require_version(self.schema_version)
        opaque_id(self.trace_id, "trace_id")
        if not isinstance(self.provider, str) or not self.provider:
            raise ContractError("invalid provider")
        if not isinstance(self.outcome, TraceOutcome):
            raise ContractError("invalid trace outcome")
        if not isinstance(self.sources, tuple) or not all(isinstance(ref, SourceRef) for ref in self.sources):
            raise ContractError("invalid trace sources")
        if bool(self.sources) != (self.outcome is TraceOutcome.GROUNDED):
            raise ContractError("invalid source count for trace outcome")

    @classmethod
    def parse(cls, raw: Mapping[str, Any]) -> Trace:
        _wire_object(raw, {"schema_version", "trace_id", "provider", "outcome", "sources"})
        try:
            outcome = TraceOutcome(raw["outcome"])
        except ValueError:
            raise ContractError("invalid trace outcome") from None
        sources = tuple(SourceRef.parse(ref) for ref in _wire_array(raw["sources"], "sources"))
        return cls(raw["trace_id"], raw["provider"], outcome, sources, raw["schema_version"])
