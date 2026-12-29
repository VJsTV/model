"""Fail-closed use-specific rights engine. Does not confer legal permission."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from .contracts import ContractError, Decision, GrantDecision, opaque_id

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
