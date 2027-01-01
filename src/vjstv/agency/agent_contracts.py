"""Finite local agent roles, plans, review records and evidence-bearing tool contracts."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import StrEnum
from hashlib import sha256
import json
import re
from types import MappingProxyType

from ..contracts import ContractError, EvidenceRef, SourceRef, Visibility, _wire_object, opaque_id, require_version
from ..rights import require_instant


def instant(value):
    require_instant(value)
    return value.astimezone(timezone.utc)


def timestamp(value):
    try:
        return instant(datetime.fromisoformat(value))
    except (TypeError, ValueError):
        raise ContractError("timezone-aware agent timestamp required") from None


def stable(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(stable(value).encode()).hexdigest()


def require_digest(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ContractError("workflow artifact requires a SHA-256 digest")


def count(value, upper, lower=1):
    if type(value) is not int or not lower <= value <= upper:
        raise ContractError("invalid agent budget or count")


def identifier(*values):
    for value in values:
        opaque_id(value, "scoped workflow identifier")


def permit(check, *values):
    try:
        return check(*values) is True
    except Exception:
        return False


class Role(StrEnum):
    TALENT = "talent_manager"
    DISCOVERY = "project_discovery"
    MATCHING = "creative_team_matching"
    BRAND = "brand_partnerships"
    SPONSORSHIP = "sponsorship_planning"
    BROADCAST = "broadcasting_intelligence"
    COMMERCIAL = "commercial_analyst"
    ENGINEERING = "engineering_assistant"


class Intent(StrEnum):
    TALENT = "review_talent"
    PROJECTS = "find_projects"
    STAFF = "staff_brief"
    BRANDS = "review_brands"
    PACKAGES = "compare_packages"
    DELIVERY = "review_delivery"
    PROGRAMMING = "review_programming"
    FINANCE = "compare_economics"
    ENGINEERING = "review_engineering"


class Tool(StrEnum):
    TALENT = "read_talent_summary"
    LEADS = "find_reviewed_leads"
    BRIEF = "read_qualified_brief"
    TEAM = "rank_feasible_teams"
    CALENDAR = "read_team_availability"
    PROSPECTS = "rank_brand_prospects"
    CLEARANCE = "read_campaign_clearance"
    PACKAGES = "compare_review_drafts"
    DELIVERY = "read_observed_delivery"
    PROGRAMMING = "read_editorial_draft"
    FINANCE = "read_cost_scenarios"
    SOURCES = "read_pinned_engineering_evidence"


class FactKey(StrEnum):
    ELIGIBLE_ARTISTS = "eligible_artists"
    LEAD_COUNT = "lead_count"
    LEAD_ID = "lead_id"
    REQUIRED_SEATS = "required_seats"
    FILLED_SEATS = "filled_seats"
    CALENDAR = "calendar"
    PROSPECTS = "prospect_count"
    INTENT = "advertiser_intent"
    CLEARANCE = "creative_clearance"
    OPTIONS = "package_option_count"
    FEE_MINOR = "fee_minor"
    CURRENCY = "currency"
    VERIFIED_MICROS = "verified_playable_micros"
    PAGE_RENDERS = "verified_page_renders"
    DELIVERY = "delivery_status"
    PROGRAMMED_SECONDS = "programmed_seconds"
    CONTRIBUTION_MINOR = "contribution_minor"
    SOURCE = "source_id"
    FIRST_LINE = "first_line"
    LAST_LINE = "last_line"


_NUMERIC = frozenset({
    FactKey.ELIGIBLE_ARTISTS, FactKey.LEAD_COUNT, FactKey.REQUIRED_SEATS, FactKey.FILLED_SEATS,
    FactKey.PROSPECTS, FactKey.OPTIONS, FactKey.FEE_MINOR, FactKey.VERIFIED_MICROS, FactKey.PAGE_RENDERS,
    FactKey.PROGRAMMED_SECONDS, FactKey.CONTRIBUTION_MINOR, FactKey.FIRST_LINE, FactKey.LAST_LINE,
})
_VALUES = {
    FactKey.CALENDAR: {"available", "unavailable", "needs_confirmation"},
    FactKey.INTENT: {"speculative_fit", "verified_inbound", "stale_request", "request_requires_review",
                     "unverified_agency_mandate"},
    FactKey.CLEARANCE: {"ALLOW", "REVIEW", "DENY"},
    FactKey.DELIVERY: {"delivered", "missed", "unknown", "disputed"},
}
_TOOL_FACTS = {
    Tool.TALENT: {FactKey.ELIGIBLE_ARTISTS},
    Tool.LEADS: {FactKey.LEAD_COUNT, FactKey.LEAD_ID},
    Tool.BRIEF: {FactKey.REQUIRED_SEATS},
    Tool.TEAM: {FactKey.FILLED_SEATS},
    Tool.CALENDAR: {FactKey.CALENDAR},
    Tool.PROSPECTS: {FactKey.PROSPECTS, FactKey.INTENT},
    Tool.CLEARANCE: {FactKey.CLEARANCE},
    Tool.PACKAGES: {FactKey.OPTIONS, FactKey.FEE_MINOR, FactKey.CURRENCY},
    Tool.DELIVERY: {FactKey.VERIFIED_MICROS, FactKey.PAGE_RENDERS, FactKey.DELIVERY},
    Tool.PROGRAMMING: {FactKey.PROGRAMMED_SECONDS},
    Tool.FINANCE: {FactKey.CONTRIBUTION_MINOR, FactKey.CURRENCY},
    Tool.SOURCES: {FactKey.SOURCE, FactKey.FIRST_LINE, FactKey.LAST_LINE},
}


class Next(StrEnum):
    VERIFY = "verify_evidence"
    COMPARE = "compare_options"
    REVIEW = "review_draft"


@dataclass(frozen=True, slots=True)
class ModelReceipt:
    action: Next
    manifest_digest: str

    def __post_init__(self):
        if not isinstance(self.action, Next) or not isinstance(self.manifest_digest, str) or not self.manifest_digest.startswith(
            "sha256:"
        ):
            raise ContractError("invalid admitted local model receipt")
        require_digest(self.manifest_digest.removeprefix("sha256:"))


class Mode(StrEnum):
    RULES = "reviewed_rules"
    MODEL = "local_model"


class Access(StrEnum):
    DRAFT = "draft"
    TOOL = "tool"
    READ = "read"
    REVIEW = "review"
    CANCEL = "cancel"


class State(StrEnum):
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    QUEUED = "queued_for_review"
    APPROVED = "reviewed_draft"
    REJECTED = "correction_requested"
    CANCELLED = "cancelled"
    STOPPED = "stopped"


class ReviewChoice(StrEnum):
    APPROVE = "approve_draft"
    RETURN = "request_correction"


@dataclass(frozen=True, slots=True)
class Plan:
    role: Role
    tools: tuple[Tool, ...]
    next_actions: tuple[Next, ...]


PLANS = MappingProxyType({
    Intent.TALENT: Plan(Role.TALENT, (Tool.TALENT,), (Next.REVIEW, Next.VERIFY)),
    Intent.PROJECTS: Plan(Role.DISCOVERY, (Tool.TALENT, Tool.LEADS), (Next.COMPARE, Next.VERIFY)),
    Intent.STAFF: Plan(Role.MATCHING, (Tool.BRIEF, Tool.TEAM, Tool.CALENDAR), (Next.COMPARE, Next.VERIFY)),
    Intent.BRANDS: Plan(Role.BRAND, (Tool.PROSPECTS,), (Next.VERIFY, Next.REVIEW)),
    Intent.PACKAGES: Plan(Role.SPONSORSHIP, (Tool.CLEARANCE, Tool.PACKAGES), (Next.COMPARE, Next.VERIFY)),
    Intent.DELIVERY: Plan(Role.BROADCAST, (Tool.DELIVERY,), (Next.VERIFY, Next.REVIEW)),
    Intent.PROGRAMMING: Plan(Role.BROADCAST, (Tool.PROGRAMMING,), (Next.COMPARE, Next.REVIEW)),
    Intent.FINANCE: Plan(Role.COMMERCIAL, (Tool.FINANCE,), (Next.COMPARE, Next.VERIFY)),
    Intent.ENGINEERING: Plan(Role.ENGINEERING, (Tool.SOURCES,), (Next.VERIFY, Next.REVIEW)),
})
PLAN_VERSION = "local-workflows-v1"

_PHRASES = {
    Intent.TALENT: ("review talent", "review artist portfolio", "artist availability"),
    Intent.PROJECTS: ("find projects", "find opportunities", "project discovery"),
    Intent.STAFF: ("staff brief", "staff the brief", "match a team", "shortlist artists"),
    Intent.BRANDS: ("review brands", "brand prospects", "find sponsors"),
    Intent.PACKAGES: ("compare packages", "compare sponsorship", "sponsor package"),
    Intent.DELIVERY: ("review delivery", "verify sponsor delivery", "delivery report"),
    Intent.PROGRAMMING: ("review programming", "themed schedule", "programme draft"),
    Intent.FINANCE: ("compare economics", "commercial scenario", "review margins"),
    Intent.ENGINEERING: ("review engineering", "inspect repository", "trace source"),
}


def classify(instruction):
    words = " " + " ".join(re.findall(r"[^\W_]+", instruction.casefold())) + " "
    matched = tuple(intent for intent, phrases in _PHRASES.items() if any(f" {phrase} " in words for phrase in phrases))
    return matched[0] if len(matched) == 1 else None


@dataclass(frozen=True, slots=True)
class Scope:
    tenant: str
    resource: str
    revision: str
    policy_revision: str

    def __post_init__(self):
        identifier(self.tenant, self.resource, self.revision, self.policy_revision)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class Budget:
    calls: int
    model_tokens: int
    wall_ms: int
    step_ms: int

    def __post_init__(self):
        count(self.calls, 24)
        count(self.model_tokens, 2048, 0)
        count(self.wall_ms, 900_000, 10)
        count(self.step_ms, min(60_000, self.wall_ms), 10)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class Handoff:
    source_task: str
    approval_id: str
    proposal_digest: str

    def __post_init__(self):
        identifier(self.source_task, self.approval_id)
        require_digest(self.proposal_digest)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class Request:
    task_id: str
    trace_id: str
    scope: Scope
    instruction: str
    mode: Mode
    budget: Budget
    handoff: Handoff | None = None

    def __post_init__(self):
        identifier(self.task_id, self.trace_id)
        if (not isinstance(self.scope, Scope) or not isinstance(self.mode, Mode) or not isinstance(self.budget, Budget)
                or not isinstance(self.instruction, str) or not self.instruction.strip() or len(self.instruction) > 1024
                or self.handoff is not None and (not isinstance(self.handoff, Handoff) or self.handoff.source_task == self.task_id)
                or any(ord(char) < 32 and char not in "\r\n\t" for char in self.instruction)):
            raise ContractError("invalid local workflow request")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__} - {"handoff"}, {"handoff"})
        require_version(raw["schema_version"])
        try:
            mode = Mode(raw["mode"])
        except (ValueError, TypeError):
            raise ContractError("unknown agent execution mode") from None
        return cls(raw["task_id"], raw["trace_id"], Scope.parse(raw["scope"]), raw["instruction"], mode,
                   Budget.parse(raw["budget"]), Handoff.parse(raw["handoff"]) if raw.get("handoff") is not None else None)


@dataclass(frozen=True, slots=True)
class Fact:
    key: FactKey
    value: str | int

    def __post_init__(self):
        if not isinstance(self.key, FactKey):
            raise ContractError("unsupported workflow fact")
        if self.key in _NUMERIC:
            count(self.value, 10**13, -10**13 if self.key is FactKey.CONTRIBUTION_MINOR else 0)
        elif self.key in _VALUES:
            if not isinstance(self.value, str) or self.value not in _VALUES[self.key]:
                raise ContractError("unsupported fact value")
        elif self.key is FactKey.CURRENCY:
            if not isinstance(self.value, str) or re.fullmatch(r"[A-Z]{3}", self.value) is None:
                raise ContractError("invalid currency")
        else:
            identifier(self.value)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"key", "value"})
        try:
            return cls(FactKey(raw["key"]), raw["value"])
        except (ValueError, TypeError):
            raise ContractError("invalid workflow fact") from None


@dataclass(frozen=True, slots=True)
class Finding:
    fact: Fact
    sources: tuple[SourceRef, ...]

    def __post_init__(self):
        if (not isinstance(self.fact, Fact) or not isinstance(self.sources, tuple) or not 1 <= len(self.sources) <= 8
                or any(not isinstance(item, SourceRef) for item in self.sources)
                or len(set(self.sources)) != len(self.sources)):
            raise ContractError("findings require exact source references")

    def to_wire(self):
        return {"fact": asdict(self.fact), "sources": [asdict(item) for item in self.sources]}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"fact", "sources"})
        if not isinstance(raw["sources"], list) or not 1 <= len(raw["sources"]) <= 8:
            raise ContractError("invalid finding sources")
        return cls(Fact.parse(raw["fact"]), tuple(SourceRef.parse(item) for item in raw["sources"]))


@dataclass(frozen=True, slots=True)
class Artifact:
    reference: EvidenceRef
    scope: Scope | None
    intent: Intent | None
    facts: tuple[Fact, ...]

    def __post_init__(self):
        if (not isinstance(self.reference, EvidenceRef) or not self.reference.reviewed
                or not isinstance(self.facts, tuple) or not 1 <= len(self.facts) <= 32
                or any(not isinstance(item, Fact) for item in self.facts)):
            raise ContractError("invalid admitted workflow artifact")
        if self.scope is None and self.intent is None and self.reference.classification is Visibility.PUBLIC:
            return
        if not isinstance(self.scope, Scope) or not isinstance(self.intent, Intent):
            raise ContractError("nonpublic or domain evidence requires an exact scope and purpose")

    def admits(self, scope, intent, pin, fact):
        return (
            (self.reference.evidence_id, self.reference.source_revision) == (pin.evidence_id, pin.source_revision)
            and (self.scope is None or (self.scope, self.intent) == (scope, intent))
            and fact in self.facts
        )


@dataclass(frozen=True, slots=True)
class Call:
    operation_id: str
    trace_id: str
    scope: Scope
    actor: str
    intent: Intent
    tool: Tool
    limit: int
    deadline: datetime

    def __post_init__(self):
        require_digest(self.operation_id)
        identifier(self.trace_id, self.actor)
        count(self.limit, 16)
        instant(self.deadline)
        if not isinstance(self.scope, Scope) or not isinstance(self.intent, Intent) or not isinstance(self.tool, Tool):
            raise ContractError("invalid scoped local tool call")
        if self.tool not in PLANS[self.intent].tools:
            raise ContractError("tool does not belong to this workflow")

    def accepts(self, findings):
        return (isinstance(findings, tuple) and 1 <= len(findings) <= self.limit
                and all(isinstance(row, Finding) and row.fact.key in _TOOL_FACTS[self.tool] for row in findings)
                and len(set(findings)) == len(findings))


@dataclass(frozen=True, slots=True)
class Approval:
    id: str
    task_id: str
    scope: Scope
    reviewer: str
    proposal_digest: str
    decided_at: datetime
    expires_at: datetime
    choice: ReviewChoice
    reference: EvidenceRef

    def __post_init__(self):
        identifier(self.id, self.task_id, self.reviewer)
        require_digest(self.proposal_digest)
        if (not isinstance(self.scope, Scope) or not isinstance(self.choice, ReviewChoice)
                or not isinstance(self.reference, EvidenceRef) or not self.reference.reviewed
                or instant(self.decided_at) >= instant(self.expires_at)):
            raise ContractError("invalid workflow approval")

    def to_wire(self):
        return {"schema_version": "1", **asdict(self), "decided_at": instant(self.decided_at).isoformat(),
                "expires_at": instant(self.expires_at).isoformat()}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        try:
            choice = ReviewChoice(raw["choice"])
        except (ValueError, TypeError):
            raise ContractError("unknown review decision") from None
        return cls(raw["id"], raw["task_id"], Scope.parse(raw["scope"]), raw["reviewer"], raw["proposal_digest"],
                   timestamp(raw["decided_at"]), timestamp(raw["expires_at"]), choice,
                   EvidenceRef.parse(raw["reference"]))
