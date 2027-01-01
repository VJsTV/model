"""Common time and admission contracts for local performance analysis."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from typing import Callable

from .contracts import ContractError, Decision, EvidenceRef, Visibility, opaque_id
from .media import MediaState, Segment
from .media_assets import canonical_digest
from .media_catalog import _wire
from .release_policy import require_digest
from .rights import RightsAction, RightsUse
from .rights_policy import RightsEngine

ROUTE = "/offline/analysis"
PURPOSE = "performance_analysis"


@dataclass(frozen=True, slots=True)
class Source:
    segment: Segment
    asset_sha256: str
    extraction: EvidenceRef
    rights: RightsUse

    def __post_init__(self):
        require_digest(self.asset_sha256)
        if (
            not isinstance(self.segment, Segment)
            or self.segment.state is not MediaState.ACTIVE
            or not isinstance(self.extraction, EvidenceRef)
            or not self.extraction.reviewed
            or not isinstance(self.rights, RightsUse)
            or self.rights.scope.action is not RightsAction.ANALYZE
            or self.rights.scope.route != ROUTE
            or self.rights.scope.purpose != PURPOSE
        ):
            raise ContractError("timed analysis requires an active source and a scoped extraction")

    @property
    def duration_ms(self):
        return self.segment.end_ms - self.segment.start_ms

    def span(self, start_ms, end_ms):
        if (
            type(start_ms) is not int
            or type(end_ms) is not int
            or not 0 <= start_ms < end_ms <= self.duration_ms
        ):
            raise ContractError("analysis interval exceeds the admitted segment")
        start = self.segment.start_ms + start_ms
        end = self.segment.start_ms + end_ms
        identity = canonical_digest((self.asset_sha256, self.segment.segment_id, start, end))
        return Segment(identity, self.segment.recording_id, start, end)

    def wire(self):
        return _wire(asdict(self) | {"rights": self.rights.to_wire()})


@dataclass(frozen=True, slots=True)
class ModelPin:
    candidate: str
    manifest_sha256: str
    license_review: EvidenceRef

    def __post_init__(self):
        opaque_id(self.candidate, "analysis candidate")
        require_digest(self.manifest_sha256)
        if not isinstance(self.license_review, EvidenceRef) or not self.license_review.reviewed:
            raise ContractError("model requires a reviewed artifact license")

    @property
    def broker_digest(self):
        return f"sha256:{self.manifest_sha256}"


def allowed(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


@dataclass(frozen=True, slots=True)
class Access:
    rights: RightsEngine
    evidence_allowed: Callable[[EvidenceRef], bool]
    binding_allowed: Callable[[Source, str], bool]
    model_allowed: Callable[[ModelPin, Source], bool]
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def require(self, source: Source, input_sha256: str, *additional: RightsAction):
        require_digest(input_sha256)
        if not (
            allowed(self.evidence_allowed, source.extraction)
            and allowed(self.binding_allowed, source, input_sha256)
        ):
            raise PermissionError("timed input is outside current evidence admission")
        for action in (RightsAction.ANALYZE, *additional):
            use = replace(source.rights, scope=replace(source.rights.scope, action=action))
            if self.rights.decide(use, self.now()).result is not Decision.ALLOW:
                raise PermissionError("timed analysis action is outside current rights")

    def require_model(self, pin: ModelPin, source: Source):
        if not (
            isinstance(pin, ModelPin)
            and allowed(self.evidence_allowed, pin.license_review)
            and allowed(self.model_allowed, pin, source)
        ):
            raise PermissionError("analysis model is outside current artifact admission")


def public_source(source: Source):
    return source.extraction.classification is Visibility.PUBLIC
