"""Read approved source observations from a pinned, offline website snapshot."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
import re

from .contracts import ContractError, EvidenceRef, Visibility, opaque_id, require_version

_COMMIT = re.compile(r"[0-9a-f]{40}")
_LOCATOR = re.compile(r"([A-Za-z0-9._/-]+)#L([1-9][0-9]{0,8})-L([1-9][0-9]{0,8})")


def _commit(value: object) -> None:
    if not isinstance(value, str) or not _COMMIT.fullmatch(value):
        raise ContractError("website snapshot requires a full commit SHA")


class ObservationKind(str, Enum):
    SOURCE = "source"
    DOCUMENTATION = "documentation"
    GENERATED = "generated"
    HISTORICAL = "historical"
    BUILD = "build"


@dataclass(frozen=True, slots=True)
class ProductObservation:
    kind: ObservationKind
    evidence: EvidenceRef
    summary: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ObservationKind) or not isinstance(self.evidence, EvidenceRef):
            raise ContractError("invalid product observation")
        _commit(self.evidence.source_revision)
        locator = _LOCATOR.fullmatch(self.evidence.locator)
        if locator is None:
            raise ContractError("website evidence requires a repository path and line range")
        path, first, last = locator.groups()
        if any(part in {"", ".", ".."} for part in path.split("/")) or int(first) > int(last):
            raise ContractError("invalid website source locator")
        if self.evidence.classification is not Visibility.PUBLIC:
            raise ContractError("product snapshots accept only public observations")
        if not isinstance(self.summary, str) or not self.summary.strip() or len(self.summary) > 1000:
            raise ContractError("invalid product observation summary")

    @classmethod
    def parse(cls, raw: Mapping) -> ProductObservation:
        if not isinstance(raw, Mapping) or raw.keys() != {"kind", "evidence", "summary"}:
            raise ContractError("invalid product observation fields")
        try:
            kind = ObservationKind(raw["kind"])
        except ValueError:
            raise ContractError("unknown product observation kind") from None
        evidence = raw["evidence"]
        if not isinstance(evidence, Mapping) or "schema_version" not in evidence:
            raise ContractError("product evidence requires an explicit schema version")
        return cls(kind, EvidenceRef.parse(evidence), raw["summary"])


@dataclass(frozen=True, slots=True)
class ProductSnapshot:
    """Public source inventory. The caller supplies the current revision and access check."""

    revision: str
    observations: tuple[ProductObservation, ...]

    def __post_init__(self) -> None:
        _commit(self.revision)
        if not isinstance(self.observations, tuple) or len(self.observations) > 256:
            raise ContractError("invalid product snapshot observations")
        if not all(isinstance(item, ProductObservation) for item in self.observations):
            raise ContractError("invalid product observation")
        ids = {item.evidence.evidence_id for item in self.observations}
        if len(ids) != len(self.observations):
            raise ContractError("duplicate product evidence ID")

    @classmethod
    def parse(cls, raw: Mapping) -> ProductSnapshot:
        if not isinstance(raw, Mapping) or raw.keys() != {"schema_version", "repository", "revision", "observations"}:
            raise ContractError("invalid product snapshot fields")
        require_version(raw["schema_version"])
        if raw["repository"] != "VJsTV/website":
            raise ContractError("unsupported product repository")
        observations = raw["observations"]
        if not isinstance(observations, list) or len(observations) > 256:
            raise ContractError("invalid product snapshot observations")
        return cls(raw["revision"], tuple(ProductObservation.parse(item) for item in observations))

    def read_source(
        self,
        evidence_id: str,
        *,
        current_revision: str,
        allowed: Callable[[EvidenceRef], bool],
    ) -> tuple[EvidenceRef, str] | None:
        """Return source evidence only while its commit and current review remain valid."""
        opaque_id(evidence_id, "evidence_id")
        _commit(current_revision)
        if self.revision != current_revision:
            return None
        for observation in self.observations:
            ref = observation.evidence
            if (ref.evidence_id == evidence_id and observation.kind is ObservationKind.SOURCE
                    and ref.source_revision == current_revision and ref.reviewed and allowed(ref) is True):
                return ref, observation.summary
        return None
