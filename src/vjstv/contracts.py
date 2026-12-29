"""Typed, versioned data contracts with conservative input validation."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any, Mapping

VERSION = "1"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}$")


class ContractError(ValueError):
    """The caller supplied an incompatible or unsafe contract."""


def require_version(value: str) -> None:
    if value != VERSION:
        raise ContractError(f"unsupported schema version: {value!r}")


def opaque_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ContractError(f"invalid {name}")
    return value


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
        allowed = {"evidence_id", "source_revision", "locator", "classification", "reviewed", "schema_version"}
        if set(raw) - allowed:
            raise ContractError("unexpected evidence fields")
        try:
            return cls(
                evidence_id=raw["evidence_id"],
                source_revision=raw["source_revision"],
                locator=raw["locator"],
                classification=Visibility(raw["classification"]),
                reviewed=raw["reviewed"],
                schema_version=raw.get("schema_version", VERSION),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise ContractError("invalid evidence reference") from exc


@dataclass(frozen=True, slots=True)
class GrantDecision:
    result: Decision
    reason: str
    grant_revision: str | None = None
    schema_version: str = VERSION

    def __post_init__(self) -> None:
        require_version(self.schema_version)
        if not isinstance(self.result, Decision) or not self.reason:
            raise ContractError("invalid grant decision")
        if self.grant_revision is not None:
            opaque_id(self.grant_revision, "grant_revision")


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
        if not isinstance(self.citations, tuple):
            raise ContractError("invalid citations")
        for cite in self.citations:
            opaque_id(cite, "citation")
        if self.abstained and self.citations:
            raise ContractError("abstention must not include citations")
        if not self.abstained and not self.citations:
            raise ContractError("grounded answer requires citations")
