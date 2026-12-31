"""Conservative layered rights, reviewed consent and read-time dependency checks."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from hashlib import sha256
import json
import re
from threading import RLock

from .contracts import ContractError, Decision, EvidenceRef, opaque_id
from .rights import (
    ConsentAction, ConsentEvent, RenditionRights, Rightsholder, RightsAction, RightsTerm, RightsUse, require_instant,
)


class RightsReason(StrEnum):
    ALLOWED = "allowed"
    AUTHORITY_UNAVAILABLE = "authority_unavailable"
    POLICY_STALE = "policy_stale"
    AGREEMENT_STALE = "agreement_stale"
    TRAINING_DISABLED = "training_disabled"
    RENDITION_UNVERIFIED = "rendition_unverified"
    EVIDENCE_UNAVAILABLE = "evidence_unavailable"
    WITHDRAWN = "withdrawn"
    DISPUTED = "disputed"
    UNLICENSED_SCOPE = "unlicensed_scope"
    TERRITORY_EXCLUDED = "territory_excluded"
    OUTSIDE_USAGE_WINDOW = "outside_usage_window"
    EXPLICIT_DENIAL = "explicit_denial"
    AGREEMENT_CONFLICT = "agreement_conflict"
    REVIEW_REQUIRED = "review_required"
    REINSTATEMENT_GRANT_REQUIRED = "reinstatement_grant_required"


_EXPLANATIONS = {
    RightsReason.ALLOWED: "Every applicable rights layer has a current permission for this use.",
    RightsReason.AUTHORITY_UNAVAILABLE: "The current rights authority is unavailable.",
    RightsReason.POLICY_STALE: "The supplied policy differs from the current authority checkpoint.",
    RightsReason.AGREEMENT_STALE: "This use requires the current agreement bundle.",
    RightsReason.TRAINING_DISABLED: "The shared policy disables training.",
    RightsReason.RENDITION_UNVERIFIED: "The exact rendition revision needs a reviewed rights profile.",
    RightsReason.EVIDENCE_UNAVAILABLE: "Required permission evidence is unavailable for this use.",
    RightsReason.WITHDRAWN: "An applicable rightsholder has withdrawn consent.",
    RightsReason.DISPUTED: "An applicable rightsholder has an unresolved dispute.",
    RightsReason.UNLICENSED_SCOPE: "An applicable layer lacks permission for this exact use.",
    RightsReason.TERRITORY_EXCLUDED: "The requested territory falls outside a required permission.",
    RightsReason.OUTSIDE_USAGE_WINDOW: "A required permission is outside its usage window.",
    RightsReason.EXPLICIT_DENIAL: "A current restriction expressly blocks this use.",
    RightsReason.AGREEMENT_CONFLICT: "An applicable agreement has conflicting candidate revisions.",
    RightsReason.REVIEW_REQUIRED: "A current term requires human review.",
    RightsReason.REINSTATEMENT_GRANT_REQUIRED: "Reinstatement requires a matching replacement permission.",
}


@dataclass(frozen=True, slots=True)
class PolicyHead:
    generation: int
    fingerprint: str

    def __post_init__(self) -> None:
        if (type(self.generation) is not int or not 1 <= self.generation < 2**53
                or not isinstance(self.fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", self.fingerprint)):
            raise ContractError("invalid rights authority checkpoint")


def _wire_value(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, frozenset):
        return sorted(value)
    raise TypeError("unsupported rights wire value")


@dataclass(frozen=True, slots=True)
class RightsPolicy:
    generation: int
    agreement_revision: str
    renditions: tuple[RenditionRights, ...]
    terms: tuple[RightsTerm, ...]
    consent: tuple[ConsentEvent, ...] = ()
    head: PolicyHead = field(init=False)
    conflicting_agreements: frozenset[str] = field(init=False)

    def __post_init__(self) -> None:
        opaque_id(self.agreement_revision, "agreement revision")
        for items, expected in ((self.renditions, RenditionRights), (self.terms, RightsTerm), (self.consent, ConsentEvent)):
            if (not isinstance(items, tuple) or len(items) > 10_000
                    or not all(isinstance(item, expected) for item in items)):
                raise ContractError("invalid rights snapshot records")
        if len({profile.key for profile in self.renditions}) != len(self.renditions):
            raise ContractError("duplicate rendition rights profile")
        previous: dict[Rightsholder, ConsentEvent] = {}
        for item in sorted(self.consent, key=lambda event: event.sequence):
            prior = previous.get(item.holder)
            if prior and (item.sequence <= prior.sequence or item.effective_at < prior.effective_at):
                raise ContractError("contradictory consent history order")
            previous[item.holder] = item
        revisions = defaultdict(set)
        for term in self.terms:
            revisions[term.agreement_id].add(term.revision)
        object.__setattr__(self, "conflicting_agreements", frozenset(key for key, items in revisions.items() if len(items) > 1))
        wire = {
            "schema_version": "1", "generation": self.generation, "agreement_revision": self.agreement_revision,
            "renditions": [asdict(item) for item in self.renditions], "terms": [asdict(item) for item in self.terms],
            "consent": [asdict(item) for item in self.consent],
        }
        fingerprint = sha256(json.dumps(wire, sort_keys=True, separators=(",", ":"), default=_wire_value).encode()).hexdigest()
        object.__setattr__(self, "head", PolicyHead(self.generation, fingerprint))


@dataclass(frozen=True, slots=True, order=True)
class RightsCitation:
    evidence_id: str
    source_revision: str


@dataclass(frozen=True, slots=True)
class RightsFinding:
    holder: Rightsholder
    result: Decision
    code: RightsReason
    citations: tuple[RightsCitation, ...] = ()


@dataclass(frozen=True, slots=True)
class RightsAuthorization:
    use: RightsUse
    head: PolicyHead
    expires_at: datetime

    def __post_init__(self) -> None:
        require_instant(self.expires_at)
        if not isinstance(self.use, RightsUse) or not isinstance(self.head, PolicyHead):
            raise ContractError("invalid rights authorization")


@dataclass(frozen=True, slots=True)
class RightsDecision:
    result: Decision
    code: RightsReason
    findings: tuple[RightsFinding, ...] = ()
    citations: tuple[RightsCitation, ...] = ()
    authorization: RightsAuthorization | None = None

    @property
    def explanation(self) -> str:
        return _EXPLANATIONS[self.code]

    def to_wire(self) -> dict:
        body = asdict(self)
        if self.authorization is not None:
            body["authorization"]["expires_at"] = _wire_value(self.authorization.expires_at)
            body["authorization"]["use"] = self.authorization.use.to_wire()
        return {"schema_version": "1", "explanation": self.explanation, **body}


def _verified(check: Callable, *args) -> bool:
    try:
        return check(*args) is True
    except Exception:
        return False


class RightsEngine:
    """The caller independently obtains the current authority head and reviewed evidence."""

    def __init__(self, read_snapshot: Callable[[], RightsPolicy], read_head: Callable[[], PolicyHead | None], *,
                 admit_evidence: Callable[[EvidenceRef, RightsUse], bool],
                 verify_consent_review: Callable[[ConsentEvent], bool]):
        self._read_snapshot = read_snapshot
        self._read_head = read_head
        self._admit_evidence = admit_evidence
        self._verify_consent_review = verify_consent_review

    def _authority_error(self, snapshot: RightsPolicy) -> RightsDecision | None:
        try:
            head = self._read_head()
        except Exception:
            head = None
        if not isinstance(head, PolicyHead):
            return RightsDecision(Decision.REVIEW, RightsReason.AUTHORITY_UNAVAILABLE)
        if head != snapshot.head:
            return RightsDecision(Decision.DENY, RightsReason.POLICY_STALE)
        return None

    def _citations(self, refs: tuple[EvidenceRef, ...], use: RightsUse) -> tuple[RightsCitation, ...] | None:
        if any(not ref.reviewed or not _verified(self._admit_evidence, ref, use) for ref in refs):
            return None
        return tuple(sorted({RightsCitation(ref.evidence_id, ref.source_revision) for ref in refs}))

    def _evaluate_holder(self, holder: Rightsholder, snapshot: RightsPolicy, use: RightsUse,
                         now: datetime, cite) -> tuple[RightsFinding, datetime | None]:
        withdrawal = dispute = replacement = None
        receipts: set[RightsCitation] = set()
        upcoming = []
        for event in sorted((item for item in snapshot.consent if item.holder == holder), key=lambda item: item.sequence):
            if event.effective_at > now:
                upcoming.append(event.effective_at)
                continue
            if event.action is ConsentAction.WITHDRAW:
                withdrawal = event
            elif event.action is ConsentAction.DISPUTE:
                dispute = event
            else:
                hold = withdrawal if event.action is ConsentAction.REINSTATE else dispute
                if (hold is not None and event.clears_sequence == hold.sequence
                        and _verified(self._verify_consent_review, event)
                        and (pins := cite(event.evidence)) is not None):
                    receipts.update(pins)
                    if event.action is ConsentAction.REINSTATE:
                        withdrawal, replacement = None, event
                    else:
                        dispute = None
        if withdrawal is not None:
            citations = cite(withdrawal.evidence) or ()
            return RightsFinding(holder, Decision.DENY, RightsReason.WITHDRAWN, citations), None

        scoped = [term for term in snapshot.terms if term.holder == holder and term.scope == use.scope]
        territorial = [term for term in scoped if use.territory in term.territories or "*" in term.territories]
        current = [term for term in territorial if term.starts_at <= now < term.expires_at]
        denied = [term for term in current if term.decision is Decision.DENY]
        if denied:
            pins = {pin for term in denied for pin in (cite(term.evidence) or ())}
            return RightsFinding(holder, Decision.DENY, RightsReason.EXPLICIT_DENIAL, tuple(sorted(pins))), None
        if dispute is not None:
            citations = cite(dispute.evidence) or ()
            return RightsFinding(holder, Decision.REVIEW, RightsReason.DISPUTED, citations), None
        if not scoped:
            return RightsFinding(holder, Decision.DENY, RightsReason.UNLICENSED_SCOPE), None
        if not territorial:
            return RightsFinding(holder, Decision.DENY, RightsReason.TERRITORY_EXCLUDED), None
        if not current:
            pins = {pin for term in territorial for pin in (cite(term.evidence) or ())}
            return RightsFinding(holder, Decision.DENY, RightsReason.OUTSIDE_USAGE_WINDOW, tuple(sorted(pins))), None
        if any(term.agreement_id in snapshot.conflicting_agreements for term in current):
            pins = {pin for term in current for pin in (cite(term.evidence) or ())}
            return RightsFinding(holder, Decision.REVIEW, RightsReason.AGREEMENT_CONFLICT, tuple(sorted(pins))), None
        for term in current:
            pins = cite(term.evidence)
            if pins is None:
                return RightsFinding(holder, Decision.REVIEW, RightsReason.EVIDENCE_UNAVAILABLE), None
            receipts.update(pins)
        if any(term.decision is Decision.REVIEW for term in current):
            return RightsFinding(holder, Decision.REVIEW, RightsReason.REVIEW_REQUIRED, tuple(sorted(receipts))), None
        if replacement is not None:
            current = [term for term in current if term.revision == replacement.replacement_revision
                       and term.starts_at >= replacement.effective_at]
            if not current:
                return RightsFinding(holder, Decision.DENY, RightsReason.REINSTATEMENT_GRANT_REQUIRED,
                                     tuple(sorted(receipts))), None
        upcoming.extend(term.starts_at for term in territorial if term.starts_at > now)
        expiry = min([term.expires_at for term in current] + upcoming)
        return RightsFinding(holder, Decision.ALLOW, RightsReason.ALLOWED, tuple(sorted(receipts))), expiry

    def decide(self, use: RightsUse, now: datetime) -> RightsDecision:
        require_instant(now)
        if not isinstance(use, RightsUse):
            raise ContractError("invalid rights request")
        if use.scope.action is RightsAction.TRAIN:
            return RightsDecision(Decision.DENY, RightsReason.TRAINING_DISABLED)
        try:
            snapshot = self._read_snapshot()
        except Exception:
            snapshot = None
        if not isinstance(snapshot, RightsPolicy):
            return RightsDecision(Decision.REVIEW, RightsReason.AUTHORITY_UNAVAILABLE)
        if (error := self._authority_error(snapshot)) is not None:
            return error
        if use.agreement_revision != snapshot.agreement_revision:
            return RightsDecision(Decision.DENY, RightsReason.AGREEMENT_STALE)
        profile = next((item for item in snapshot.renditions if item.key == use.scope.rendition), None)
        if profile is None:
            return RightsDecision(Decision.REVIEW, RightsReason.RENDITION_UNVERIFIED)
        checked: set[EvidenceRef] = set()

        def cite(refs):
            pins = self._citations(refs, use)
            if pins is not None:
                checked.update(refs)
            return pins

        pins = cite(profile.evidence)
        if pins is None:
            return RightsDecision(Decision.REVIEW, RightsReason.EVIDENCE_UNAVAILABLE)
        evaluated = [self._evaluate_holder(holder, snapshot, use, now, cite) for holder in sorted(profile.holders)]
        findings = tuple(finding for finding, _ in evaluated)
        citations = tuple(sorted(set(pins) | {pin for finding in findings for pin in finding.citations}))
        ordered = sorted(checked, key=lambda source: (source.evidence_id, source.source_revision, source.locator))
        current = all(_verified(self._admit_evidence, ref, use) for ref in ordered)
        if (error := self._authority_error(snapshot)) is not None:
            return error
        for outcome in (Decision.DENY, Decision.REVIEW):
            if (blocking := next((item for item in findings if item.result is outcome), None)) is not None:
                if not current:
                    return RightsDecision(outcome, blocking.code)
                return RightsDecision(outcome, blocking.code, findings, citations)
        if not current:
            return RightsDecision(Decision.REVIEW, RightsReason.EVIDENCE_UNAVAILABLE)
        expires_at = min(expiry for _, expiry in evaluated if expiry is not None)
        return RightsDecision(Decision.ALLOW, RightsReason.ALLOWED, findings, citations,
                              RightsAuthorization(use, snapshot.head, expires_at))

    def revalidate(self, authorization: RightsAuthorization, now: datetime) -> bool:
        require_instant(now)
        if not isinstance(authorization, RightsAuthorization) or now >= authorization.expires_at:
            return False
        return self.decide(authorization.use, now).authorization == authorization


class RightsDependencies:
    """Local cache dependency registry. Read-time checks precede any background purge."""

    def __init__(self, engine: RightsEngine):
        self._engine = engine
        self._dependencies: dict[str, RightsAuthorization] = {}
        self._lock = RLock()

    def remember(self, dependent_id: str, use: RightsUse, now: datetime) -> RightsDecision:
        opaque_id(dependent_id, "dependent_id")
        decision = self._engine.decide(use, now)
        with self._lock:
            if decision.authorization is None:
                self._dependencies.pop(dependent_id, None)
            else:
                self._dependencies[dependent_id] = decision.authorization
        return decision

    def can_serve(self, dependent_id: str, use: RightsUse, now: datetime) -> bool:
        with self._lock:
            pin = self._dependencies.get(dependent_id)
        if pin is None or pin.use != use or not self._engine.revalidate(pin, now):
            return False
        with self._lock:
            return self._dependencies.get(dependent_id) is pin

    def invalidate(self, now: datetime) -> tuple[str, ...]:
        with self._lock:
            observed = tuple(self._dependencies.items())
        invalid = {key: pin for key, pin in observed if not self._engine.revalidate(pin, now)}
        removed = []
        with self._lock:
            for key, pin in invalid.items():
                if self._dependencies.get(key) is pin:
                    del self._dependencies[key]
                    removed.append(key)
        return tuple(sorted(removed))
