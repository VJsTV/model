"""Bidirectional matching over admitted revisions with shared hard eligibility."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
import re
from unicodedata import normalize

from ..contracts import ContractError, Decision, EvidenceRef, opaque_id


class Mode(StrEnum):
    RULES = "rules"
    LEXICAL = "lexical"
    LOCAL_EMBEDDING = "local_embedding"


class Basis(StrEnum):
    VERIFIED = "verified"
    DECLARED = "declared"
    INFERRED = "inferred"


class Gate(StrEnum):
    MANDATE = "mandate"
    OPPORTUNITY = "opportunity"
    AVAILABILITY = "availability"
    GEOGRAPHY = "geography"
    CONFLICT = "conflict"
    RIGHTS = "rights"
    PREFERENCES = "preferences"
    COMMERCIAL = "commercial"


def _ids(*values):
    for value in values:
        opaque_id(value, "matching identifier")


def _refs(refs):
    if not isinstance(refs, tuple) or not refs or len(refs) > 24 or any(
        not isinstance(ref, EvidenceRef) or not ref.reviewed for ref in refs
    ):
        raise ContractError("matching requires reviewed evidence references")


def _amount(value):
    if value is not None and (type(value) is not int or not 0 <= value <= 10**12):
        raise ContractError("matching money uses nonnegative integer minor units")


def _currency(value):
    if value is not None and (
        not isinstance(value, str) or not re.fullmatch(r"[A-Z]{3}", value) or value in {"XXX", "XTS"}
    ):
        raise ContractError("matching needs an explicit currency code")


def _terms(text):
    return frozenset(re.findall(r"[^\W_]+", normalize("NFKC", text).casefold()))


def _allow(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


def citations(refs):
    return [{"evidence_id": key, "source_revision": revision}
            for key, revision in sorted({(ref.evidence_id, ref.source_revision) for ref in refs})]


@dataclass(frozen=True, slots=True)
class Scope:
    tenant_id: str
    principal: str

    def __post_init__(self):
        _ids(self.tenant_id, self.principal)


@dataclass(frozen=True, slots=True)
class Pin:
    tenant_id: str
    record_id: str
    revision: str
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        _ids(self.tenant_id, self.record_id, self.revision)
        _refs(self.evidence)


@dataclass(frozen=True, slots=True)
class Feature:
    term: str
    basis: Basis
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.term)
        _refs((self.evidence,))
        if not isinstance(self.basis, Basis):
            raise ContractError("invalid feature origin")


@dataclass(frozen=True, slots=True)
class Description:
    """A reviewed presentation summary, never an untrusted brief or offer body."""

    text: str = field(repr=False)
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        if not isinstance(self.text, str) or not 1 <= len(self.text.strip()) <= 1500 or any(
            ord(char) < 32 for char in self.text
        ):
            raise ContractError("invalid matching presentation summary")
        _refs(self.evidence)


@dataclass(frozen=True, slots=True, order=True)
class Quantity:
    resource_id: str
    count: int

    def __post_init__(self):
        _ids(self.resource_id)
        if type(self.count) is not int or not 1 <= self.count <= 1000:
            raise ContractError("resource quantities must be positive bounded integers")


def _resources(values):
    if not isinstance(values, tuple) or len(values) > 32 or any(
        not isinstance(item, Quantity) for item in values
    ) or len({item.resource_id for item in values}) != len(values):
        raise ContractError("duplicate or invalid resource quantities")


def _bag(values):
    if not isinstance(values, frozenset) or len(values) > 100:
        raise ContractError("invalid matching term set")
    _ids(*values)


@dataclass(frozen=True, slots=True)
class Role:
    seat_id: str
    role_id: str
    required: frozenset[str]
    preferred: frozenset[str]
    evidence: tuple[EvidenceRef, ...]
    equipment: tuple[Quantity, ...] = ()

    def __post_init__(self):
        _ids(self.seat_id, self.role_id)
        _bag(self.required)
        _bag(self.preferred)
        _refs(self.evidence)
        _resources(self.equipment)


@dataclass(frozen=True, slots=True)
class Project:
    pin: Pin
    kind: str
    territory: str
    roles: tuple[Role, ...]
    styles: tuple[Feature, ...]
    description: Description | None
    currency: str | None
    budget_minor: int | None
    fixed_cost_minor: int | None
    capacity: tuple[Quantity, ...] = ()

    def __post_init__(self):
        _ids(self.kind)
        _currency(self.currency)
        _amount(self.budget_minor)
        _amount(self.fixed_cost_minor)
        _resources(self.capacity)
        if (
            not isinstance(self.pin, Pin) or not isinstance(self.territory, str)
            or not re.fullmatch("[A-Z]{2}", self.territory)
            or not isinstance(self.roles, tuple) or not 1 <= len(self.roles) <= 16
            or any(not isinstance(row, Role) for row in self.roles)
            or len({row.seat_id for row in self.roles}) != len(self.roles)
            or (self.description is not None and not isinstance(self.description, Description))
        ):
            raise ContractError("invalid matching project")
        _features(self.styles)


@dataclass(frozen=True, slots=True)
class Artist:
    pin: Pin
    group: str
    roles: tuple[Feature, ...]
    capabilities: tuple[Feature, ...]
    styles: tuple[Feature, ...]
    preferences: tuple[Feature, ...]
    description: Description | None

    def __post_init__(self):
        _ids(self.group)
        if not isinstance(self.pin, Pin) or self.description is not None and not isinstance(self.description, Description):
            raise ContractError("invalid artist profile")
        for rows in (self.roles, self.capabilities, self.styles, self.preferences):
            _features(rows)


def _features(rows):
    if not isinstance(rows, tuple) or len(rows) > 100 or any(not isinstance(row, Feature) for row in rows):
        raise ContractError("invalid structured feature projection")


@dataclass(frozen=True, slots=True)
class Quote:
    currency: str | None
    fee_minor: int | None
    travel_minor: int | None
    other_minor: int | None
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        _currency(self.currency)
        for value in (self.fee_minor, self.travel_minor, self.other_minor):
            _amount(value)
        _refs(self.evidence)

    @property
    def total(self):
        values = self.fee_minor, self.travel_minor, self.other_minor
        return sum(values) if all(value is not None for value in values) else None


@dataclass(frozen=True, slots=True)
class GateDecision:
    gate: Gate
    decision: Decision
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        if not isinstance(self.gate, Gate) or not isinstance(self.decision, Decision):
            raise ContractError("invalid matching gate decision")
        _refs(self.evidence)


@dataclass(frozen=True, slots=True)
class PairReview:
    project: Pin
    artist: Pin
    seat_id: str
    controls: tuple[GateDecision, ...]
    quote: Quote | None
    people: frozenset[str]
    equipment: tuple[Quantity, ...] = ()

    def __post_init__(self):
        _ids(self.seat_id)
        _bag(self.people)
        _resources(self.equipment)
        if (
            not isinstance(self.project, Pin) or not isinstance(self.artist, Pin)
            or not isinstance(self.controls, tuple) or len(self.controls) > len(Gate)
            or any(not isinstance(item, GateDecision) for item in self.controls)
            or len({row.gate for row in self.controls}) != len(self.controls)
            or (self.quote is not None and not isinstance(self.quote, Quote))
        ):
            raise ContractError("invalid pair policy review")


@dataclass(frozen=True, slots=True)
class SemanticSignal:
    score_bps: int
    model_revision: str
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        _ids(self.model_revision)
        _refs(self.evidence)
        if type(self.score_bps) is not int or not -10_000 <= self.score_bps <= 10_000:
            raise ContractError("local embedding score must have bounded basis points")


@dataclass(frozen=True, slots=True)
class Authority:
    permit: Callable[[Scope, Pin, Pin], bool]
    evidence: Callable[[Scope, EvidenceRef], bool]
    review: Callable[[Scope, Project, Artist, Role], PairReview | None]

    def current(self, scope, refs):
        return all(_allow(self.evidence, scope, ref) for ref in refs)


@dataclass(frozen=True, slots=True)
class Trace:
    code: str
    decision: Decision
    evidence: tuple[EvidenceRef, ...]

    def to_wire(self):
        return {"code": self.code, "decision": self.decision.value, "rule_revision": "agency-eligibility-v1",
                "citations": citations(self.evidence)}


@dataclass(frozen=True, slots=True)
class Reason:
    signal: str
    points: int
    evidence: tuple[EvidenceRef, ...]
    rule_revision: str

    def to_wire(self):
        return {"signal": self.signal, "points": self.points, "rule_revision": self.rule_revision,
                "citations": citations(self.evidence)}


@dataclass(frozen=True, slots=True)
class _Assessed:
    trace: tuple[Trace, ...]
    review: PairReview | None

    @property
    def decision(self):
        verdicts = {row.decision for row in self.trace}
        return Decision.DENY if Decision.DENY in verdicts else Decision.REVIEW if Decision.REVIEW in verdicts else Decision.ALLOW


@dataclass(frozen=True, slots=True)
class _Scored:
    project: Project
    artist: Artist
    role: Role
    assessment: _Assessed
    reasons: tuple[Reason, ...]

    @property
    def score(self):
        return sum(row.points for row in self.reasons)

    def wire(self):
        return {
            "project_id": self.project.pin.record_id, "project_revision": self.project.pin.revision,
            "artist_id": self.artist.pin.record_id, "artist_revision": self.artist.pin.revision,
            "seat_id": self.role.seat_id, "score": self.score,
            "reasons": [reason.to_wire() for reason in self.reasons],
            "eligibility": [row.to_wire() for row in self.assessment.trace],
        }


class Matcher:
    def __init__(
        self, authority: Authority, *,
        semantic: Callable[[Scope, Description, Description], SemanticSignal | None] | None = None,
    ):
        self.authority = authority
        self.semantic = semantic

    def _active(self, scope, features, *, verified=False):
        admitted = {}
        for row in features:
            if (not verified or row.basis is Basis.VERIFIED) and self.authority.current(scope, (row.evidence,)):
                admitted.setdefault(row.term, row)
        return admitted

    def _assess(self, scope: Scope, project: Project, artist: Artist, role: Role) -> _Assessed | None:
        p, a = project.pin, artist.pin
        anchor = p.evidence + a.evidence
        if (
            scope.tenant_id != p.tenant_id or scope.tenant_id != a.tenant_id
            or not _allow(self.authority.permit, scope, p, a)
            or not self.authority.current(scope, anchor)
        ):
            return None
        try:
            review = self.authority.review(scope, project, artist, role)
        except Exception:
            review = None
        if isinstance(review, PairReview) and (review.project, review.artist, review.seat_id) == (p, a, role.seat_id):
            controls = {item.gate: item for item in review.controls}
        else:
            review, controls = None, {}
        trace = []
        for gate in Gate:
            row = controls.get(gate)
            if row is not None and self.authority.current(scope, row.evidence):
                trace.append(Trace(gate.value, row.decision, row.evidence))
            else:
                trace.append(Trace(gate.value, Decision.REVIEW, anchor))

        active_roles = self._active(scope, artist.roles, verified=True)
        active_skills = self._active(scope, artist.capabilities, verified=True)
        if not self.authority.current(scope, role.evidence):
            trace.append(Trace("verified_capabilities", Decision.REVIEW, anchor))
        elif role.role_id not in active_roles or not role.required <= active_skills.keys():
            trace.append(Trace("verified_capabilities", Decision.REVIEW, role.evidence + anchor))
        else:
            proof = role.evidence + (active_roles[role.role_id].evidence,) + tuple(
                active_skills[name].evidence for name in sorted(role.required)
            )
            trace.append(Trace("verified_capabilities", Decision.ALLOW, proof))
        if (
            review is None or review.quote is None or project.budget_minor is None
            or project.fixed_cost_minor is None or project.currency is None or review.quote.currency is None
            or review.quote.total is None or not self.authority.current(scope, review.quote.evidence)
        ):
            trace.append(Trace("budget", Decision.REVIEW, anchor))
        else:
            quote = review.quote
            approved = quote.currency == project.currency and quote.total + project.fixed_cost_minor <= project.budget_minor
            trace.append(Trace("budget", Decision.ALLOW if approved else Decision.DENY, p.evidence + quote.evidence))
        if not review or not review.people:
            trace.append(Trace("resource_identity", Decision.REVIEW, anchor))
        else:
            limits = {item.resource_id: item.count for item in project.capacity}
            counts = _demand(role, review)
            state = (Decision.REVIEW if any(key not in limits for key in counts)
                     else Decision.DENY if any(value > limits[key] for key, value in counts.items())
                     else Decision.ALLOW)
            trace.append(Trace("shared_resources", state, role.evidence if self.authority.current(
                scope, role.evidence
            ) else anchor))
        return _Assessed(tuple(trace), review)

    def _reasons(self, scope, project, artist, role, mode):
        reasons = []
        skills = self._active(scope, artist.capabilities, verified=True)
        if preferred := role.preferred & skills.keys():
            refs = role.evidence + tuple(skills[name].evidence for name in sorted(preferred))
            reasons.append(Reason("preferred_verified_skills", min(5, len(preferred)) * 220, refs, "agency-rules-v1"))
        styles = self._active(scope, artist.styles)
        needs = self._active(scope, project.styles)
        if shared := styles.keys() & needs.keys():
            refs = tuple(ref for name in sorted(shared) for ref in (styles[name].evidence, needs[name].evidence))
            reasons.append(Reason("style_overlap", 600 * len(shared) // (len(styles.keys() | needs.keys())), refs,
                                  "agency-rules-v1"))
        preferences = self._active(scope, artist.preferences)
        if project.kind in preferences:
            reasons.append(Reason("artist_project_preference", 180, project.pin.evidence +
                                  (preferences[project.kind].evidence,), "agency-rules-v1"))
        left, right = project.description, artist.description
        if left is None or right is None or not self.authority.current(scope, left.evidence + right.evidence):
            return tuple(reasons)
        if mode is Mode.LEXICAL:
            a, b = _terms(left.text), _terms(right.text)
            if overlap := a & b:
                reasons.append(Reason("lexical_overlap", 1800 * len(overlap) // len(a | b), left.evidence + right.evidence,
                                      "agency-lexical-v1"))
        if mode is Mode.LOCAL_EMBEDDING and self.semantic is not None:
            try:
                match = self.semantic(scope, left, right)
            except Exception:
                match = None
            if isinstance(match, SemanticSignal) and self.authority.current(scope, match.evidence):
                reasons.append(Reason("local_embedding_similarity", max(match.score_bps, 0) * 2 // 10,
                                      left.evidence + right.evidence + match.evidence, match.model_revision))
        return tuple(reasons)

    def _candidate(self, scope, project, artist, role, mode):
        result = self._assess(scope, project, artist, role)
        if result is None:
            return None
        reasons = ()
        if result.decision is Decision.ALLOW:
            requirements = next(row for row in result.trace if row.code == "verified_capabilities")
            reasons = (Reason("verified_role_requirements", 0, requirements.evidence, "agency-rules-v1"),
                       *self._reasons(scope, project, artist, role, mode))
        return _Scored(project, artist, role, result, reasons)

    def _current(self, scope, candidate):
        return (
            self._assess(scope, candidate.project, candidate.artist, candidate.role) == candidate.assessment
            and all(self.authority.current(scope, reason.evidence) for reason in candidate.reasons)
        )

    def _recommend(self, scope, candidates, direction, mode, limit):
        rows = [row for row in candidates if row is not None and self._current(scope, row)]
        accepted = [row for row in rows if row.assessment.decision is Decision.ALLOW]
        key = _project_order if direction == "projects" else _artist_order
        ranked = sorted(accepted, key=key)
        picked, seen, groups = [], set(), Counter()
        for diverse in (True, False):
            for row in ranked:
                group = row.project.kind if direction == "projects" else row.artist.group
                record_id = row.project.pin.record_id if direction == "projects" else row.artist.pin.record_id
                if record_id in seen or diverse and groups[group] >= 2:
                    continue
                picked.append(row)
                groups[group] += 1
                seen.add(record_id)
                if len(picked) >= limit:
                    break
            if len(picked) >= limit:
                break
        rejected = [row for row in rows if row.assessment.decision is not Decision.ALLOW]
        before_output = [row for row in picked if self._current(scope, row)]
        current_rejections = [row for row in rejected if self._current(scope, row)]
        final = [row for row in before_output if self._current(scope, row)]
        return {
            "schema_version": "1", "direction": direction, "mode": mode.value,
            "recommendations": [row.wire() for row in final],
            "rejected": [
                {"project_id": row.project.pin.record_id, "artist_id": row.artist.pin.record_id,
                 "seat_id": row.role.seat_id, "decision": row.assessment.decision.value,
                 "issues": [trace.to_wire() for trace in row.assessment.trace if trace.decision is not Decision.ALLOW]}
                for row in current_rejections
            ],
        }

    def match_projects(self, scope: Scope, artist: Artist, projects: Iterable[Project], *,
                       mode: Mode = Mode.RULES, limit: int = 5) -> dict:
        _validate(scope, mode, limit)
        offers = _unique(projects, Project, scope)
        if not isinstance(artist, Artist):
            raise ContractError("matching requires a structured artist")
        return self._recommend(scope, (
            self._candidate(scope, project, artist, role, mode)
            for project in offers for role in sorted(project.roles, key=lambda row: row.seat_id)
        ), "projects", mode, limit)

    def shortlist_artists(self, scope: Scope, project: Project, seat_id: str, artists: Iterable[Artist], *,
                          mode: Mode = Mode.RULES, limit: int = 5) -> dict:
        _validate(scope, mode, limit)
        _ids(seat_id)
        if not isinstance(project, Project):
            raise ContractError("matching requires a structured project")
        seat = next((role for role in project.roles if role.seat_id == seat_id), None)
        if seat is None:
            raise ContractError("unknown project role seat")
        return self._recommend(scope, (self._candidate(scope, project, artist, seat, mode)
                                       for artist in _unique(artists, Artist, scope)), "artists", mode, limit)


def _demand(role, review):
    equipment = Counter({item.resource_id: item.count for item in role.equipment})
    equipment.update({item.resource_id: item.count for item in review.equipment})
    return equipment


def _validate(scope, mode, limit):
    if not isinstance(scope, Scope) or not isinstance(mode, Mode) or type(limit) is not int or not 1 <= limit <= 20:
        raise ContractError("invalid scoped matching request")


def _unique(items, kind, scope):
    selected = {}
    for count, item in enumerate(items, 1):
        if count > 2000 or not isinstance(item, kind):
            raise ContractError("invalid or oversized matching corpus")
        key = item.pin.record_id
        if item.pin.tenant_id != scope.tenant_id:
            continue
        if key in selected and selected[key] != item:
            raise ContractError("conflicting revisions of the same matching record")
        selected[key] = item
    return tuple(selected[key] for key in sorted(selected))


def _project_order(row):
    return -row.score, row.project.pin.record_id, row.role.seat_id


def _artist_order(row):
    return -row.score, row.artist.pin.record_id
