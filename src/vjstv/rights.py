"""Fail-closed use-specific rights engine. Does not confer legal permission."""
from __future__ import annotations
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import StrEnum
import re

from .contracts import ContractError, Decision, EvidenceRef, GrantDecision, opaque_id

ACTIONS = frozenset({"view", "embed", "download", "analyze", "transcribe", "transform", "publish", "train"})


@dataclass(frozen=True, slots=True)
class Grant:
    asset_id: str
    action: str
    territory: str
    expires_at: datetime
    revision: str
    verified: bool
    withdrawn: bool = False

    def __post_init__(self) -> None:
        opaque_id(self.asset_id, "asset_id")
        opaque_id(self.revision, "revision")
        if self.action not in ACTIONS or not isinstance(self.territory, str) or not self.territory:
            raise ContractError("invalid grant scope")
        if self.expires_at.tzinfo is None:
            raise ContractError("grant expiry must be timezone aware")
        if not isinstance(self.verified, bool) or not isinstance(self.withdrawn, bool):
            raise ContractError("invalid grant flags")


def evaluate(grants: tuple[Grant, ...], asset_id: str, action: str, territory: str, now: datetime | None = None) -> GrantDecision:
    """Deny unknowns and explicit withdrawals; grant actions do not inherit one another."""
    opaque_id(asset_id, "asset_id")
    if action not in ACTIONS or not territory:
        return GrantDecision(Decision.DENY, "unknown action or territory")
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        raise ContractError("clock must be timezone aware")
    relevant = [g for g in grants if g.asset_id == asset_id]
    if any(g.withdrawn for g in relevant):
        return GrantDecision(Decision.DENY, "asset withdrawn")
    exact = [g for g in relevant if g.action == action and g.territory in (territory, "*")]
    if not exact:
        return GrantDecision(Decision.DENY, "no scoped permission")
    current = [g for g in exact if g.expires_at > clock]
    if not current:
        return GrantDecision(Decision.DENY, "permission expired")
    if any(not g.verified for g in current):
        return GrantDecision(Decision.REVIEW, "rights evidence not verified")
    chosen = sorted(current, key=lambda g: (g.expires_at, g.revision))[0]
    return GrantDecision(Decision.ALLOW, "verified scoped permission", chosen.revision)


class RightsLayer(StrEnum):
    CREATOR = "creator"
    PERFORMER = "performer"
    RECORDING = "recording"
    VISUAL = "visual"
    MUSIC = "music"


class RightsAction(StrEnum):
    VIEW = "view"
    EMBED = "embed"
    DOWNLOAD = "download"
    BROADCAST = "broadcast"
    COMMERCIAL_CAMPAIGN = "commercial_campaign"
    EDIT = "edit"
    ANALYZE = "analyze"
    TRANSCRIBE = "transcribe"
    LICENSE = "license"
    REDISTRIBUTE = "redistribute"
    PRESERVE = "preserve"
    PUBLISH = "publish"
    TRAIN = "train"


def require_instant(value: datetime) -> None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ContractError("timezone-aware rights time required")


def _territory(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{2}", value) is not None


def _evidence_refs(refs: tuple[EvidenceRef, ...]) -> None:
    if (not isinstance(refs, tuple) or not 1 <= len(refs) <= 16
            or not all(isinstance(ref, EvidenceRef) for ref in refs)):
        raise ContractError("rights evidence references required")


@dataclass(frozen=True, slots=True, order=True)
class Rightsholder:
    layer: RightsLayer
    holder_id: str

    def __post_init__(self) -> None:
        opaque_id(self.holder_id, "holder_id")
        if not isinstance(self.layer, RightsLayer):
            raise ContractError("invalid rights layer")


@dataclass(frozen=True, slots=True)
class RightsScope:
    licensee_id: str
    edition_id: str
    rendition_id: str
    rendition_revision: str
    route: str
    action: RightsAction
    purpose: str

    def __post_init__(self) -> None:
        for value in (self.licensee_id, self.edition_id, self.rendition_id,
                      self.rendition_revision, self.purpose):
            opaque_id(value, "rights scope identifier")
        if self.route != "/":
            route_id = self.route.removeprefix("/") if isinstance(self.route, str) else self.route
            opaque_id(route_id, "rights route")
        if not isinstance(self.action, RightsAction):
            raise ContractError("invalid rights action")

    @property
    def rendition(self) -> tuple[str, str, str]:
        return self.edition_id, self.rendition_id, self.rendition_revision


@dataclass(frozen=True, slots=True)
class RightsUse:
    scope: RightsScope
    territory: str
    agreement_revision: str

    def __post_init__(self) -> None:
        if not isinstance(self.scope, RightsScope) or not _territory(self.territory):
            raise ContractError("invalid rights request scope or territory")
        opaque_id(self.agreement_revision, "agreement_revision")

    def to_wire(self) -> dict:
        return {"schema_version": "1", **asdict(self)}

    @classmethod
    def parse(cls, raw: Mapping) -> RightsUse:
        if (not isinstance(raw, Mapping) or raw.keys() != {
            "schema_version", "scope", "territory", "agreement_revision",
        } or raw["schema_version"] != "1" or not isinstance(raw["scope"], Mapping)):
            raise ContractError("invalid rights request fields")
        try:
            scope = {**raw["scope"], "action": RightsAction(raw["scope"]["action"])}
            return cls(RightsScope(**scope), raw["territory"], raw["agreement_revision"])
        except (ValueError, KeyError, TypeError):
            raise ContractError("invalid rights request") from None


@dataclass(frozen=True, slots=True)
class RenditionRights:
    edition_id: str
    rendition_id: str
    rendition_revision: str
    holders: tuple[Rightsholder, ...]
    absent_layers: frozenset[RightsLayer]
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        for value in self.key:
            opaque_id(value, "rendition identifier")
        _evidence_refs(self.evidence)
        if (not isinstance(self.holders, tuple) or not 1 <= len(self.holders) <= 128
                or not all(isinstance(holder, Rightsholder) for holder in self.holders)
                or len(set(self.holders)) != len(self.holders)
                or not isinstance(self.absent_layers, frozenset)
                or not all(isinstance(layer, RightsLayer) for layer in self.absent_layers)):
            raise ContractError("invalid rendition rights profile")
        present = {holder.layer for holder in self.holders}
        if (RightsLayer.CREATOR not in present or present & self.absent_layers
                or present | self.absent_layers != set(RightsLayer)):
            raise ContractError("every rights layer requires a holder or an explicit absence")

    @property
    def key(self) -> tuple[str, str, str]:
        return self.edition_id, self.rendition_id, self.rendition_revision


@dataclass(frozen=True, slots=True)
class RightsTerm:
    holder: Rightsholder
    scope: RightsScope
    agreement_id: str
    revision: str
    decision: Decision
    territories: frozenset[str]
    starts_at: datetime
    expires_at: datetime
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self) -> None:
        opaque_id(self.agreement_id, "agreement_id")
        opaque_id(self.revision, "agreement revision")
        require_instant(self.starts_at)
        require_instant(self.expires_at)
        _evidence_refs(self.evidence)
        if (not isinstance(self.holder, Rightsholder) or not isinstance(self.scope, RightsScope)
                or not isinstance(self.decision, Decision) or self.starts_at >= self.expires_at
                or not isinstance(self.territories, frozenset) or not self.territories
                or not all(country == "*" or _territory(country) for country in self.territories)
                or ("*" in self.territories and len(self.territories) != 1)):
            raise ContractError("invalid rights term")


class ConsentAction(StrEnum):
    DISPUTE = "dispute"
    RESOLVE = "resolve"
    WITHDRAW = "withdraw"
    REINSTATE = "reinstate"


@dataclass(frozen=True, slots=True)
class ConsentEvent:
    holder: Rightsholder
    sequence: int
    action: ConsentAction
    effective_at: datetime
    recorded_by: str
    evidence: tuple[EvidenceRef, ...]
    reviewer_id: str | None = None
    clears_sequence: int | None = None
    replacement_revision: str | None = None

    def __post_init__(self) -> None:
        require_instant(self.effective_at)
        opaque_id(self.recorded_by, "recorded_by")
        _evidence_refs(self.evidence)
        if (not isinstance(self.holder, Rightsholder) or not isinstance(self.action, ConsentAction)
                or type(self.sequence) is not int or not 1 <= self.sequence < 2**53):
            raise ContractError("invalid consent event")
        if self.action in {ConsentAction.RESOLVE, ConsentAction.REINSTATE}:
            opaque_id(self.reviewer_id, "reviewer_id")
            if (self.reviewer_id == self.recorded_by or type(self.clears_sequence) is not int
                    or not 1 <= self.clears_sequence < self.sequence):
                raise ContractError("consent clearance requires a separate reviewer and earlier event")
        elif self.reviewer_id is not None or self.clears_sequence is not None:
            raise ContractError("unexpected consent clearance fields")
        if self.action is ConsentAction.REINSTATE:
            opaque_id(self.replacement_revision, "replacement agreement revision")
        elif self.replacement_revision is not None:
            raise ContractError("unexpected replacement agreement revision")
