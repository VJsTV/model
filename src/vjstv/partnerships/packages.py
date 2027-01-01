"""Private cost estimates, exact budget comparisons and client-safe sponsorship drafts."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import StrEnum
import re

from ..contracts import ContractError, EvidenceRef, Visibility, _wire_object, require_version
from .inventory import (
    Access, Campaign, Claim, Inventory, InventoryConflict, InventoryDenied, Placement, Pool, Preview, Scope, Slot, Surface,
    Window, _digest, _enum, _ids, _instant, _integer, _ref, _stamp, _tuple, _utc, _yes, citations, claim_set, fingerprint,
)


class PackageKind(StrEnum):
    CHANNEL = "channel_only"
    PLATFORM = "platform_only"
    COMBINED = "combined"


class PackageAccess(StrEnum):
    COMPARE = "compare"
    CLIENT_DRAFT = "client_draft"
    HOLD = "hold"
    APPROVE = "approve"


class Metric(StrEnum):
    PLAYBACK_SECONDS = "observed_playback_seconds"
    PAGE_RENDERS = "observed_page_renders"
    IMPRESSIONS = "measured_impressions"
    UNIQUE_VIEWERS = "measured_unique_viewers"


class Remedy(StrEnum):
    REVIEW_REPLACEMENT = "review_replacement_placement"
    REVIEW_SERVICE_CREDIT = "review_service_credit"


def _currency(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Z]{3}", value) is None or value in {"XXX", "XTS"}:
        raise ContractError("a package requires an explicit currency")


def _amount(value):
    if value is not None:
        _integer(value, 10**12, 0)


@dataclass(frozen=True, slots=True)
class Rate:
    slot: str
    slot_revision: int
    revision: int
    currency: str
    validity: Window
    fee_minor: int | None
    production_minor: int | None
    rights_minor: int | None
    talent_minor: int | None
    opportunity_minor: int | None
    sales_commission_bps: int | None
    evidence: EvidenceRef
    disclosure_evidence: EvidenceRef
    remedy: Remedy

    def __post_init__(self):
        _ids(self.slot)
        _integer(self.slot_revision, 999_999)
        _integer(self.revision, 999_999)
        _currency(self.currency)
        if not isinstance(self.validity, Window) or not isinstance(self.remedy, Remedy):
            raise ContractError("invalid rate validity or placement remedy")
        for value in (self.fee_minor, self.production_minor, self.rights_minor, self.talent_minor,
                      self.opportunity_minor):
            _amount(value)
        if self.sales_commission_bps is not None:
            _integer(self.sales_commission_bps, 10_000, 0)
        _ref(self.evidence)
        _ref(self.disclosure_evidence)
        if self.disclosure_evidence.classification is not Visibility.PUBLIC:
            raise ContractError("client pricing requires an admitted disclosure reference")

    @property
    def resolved(self):
        return all(value is not None for value in (self.fee_minor, self.production_minor, self.rights_minor,
                   self.talent_minor, self.opportunity_minor, self.sales_commission_bps))

    def to_wire(self):
        return {"schema_version": "1", **asdict(self), "validity": self.validity.to_wire()}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        fields = {name: value for name, value in raw.items() if name != "schema_version"}
        fields["validity"] = Window.parse(fields["validity"])
        fields["evidence"] = EvidenceRef.parse(fields["evidence"])
        fields["disclosure_evidence"] = EvidenceRef.parse(fields["disclosure_evidence"])
        fields["remedy"] = _enum(Remedy, fields["remedy"])
        return cls(**fields)


@dataclass(frozen=True, slots=True)
class Priority:
    placement: Placement
    weight: int

    def __post_init__(self):
        if not isinstance(self.placement, Placement):
            raise ContractError("invalid package preference")
        _integer(self.weight, 100)

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"placement", "weight"})
        return cls(_enum(Placement, raw["placement"]), raw["weight"])


@dataclass(frozen=True, slots=True)
class Request:
    campaign: Campaign
    currency: str
    budget_minor: int | None
    candidates: tuple[Claim, ...]
    priorities: tuple[Priority, ...] = ()

    def __post_init__(self):
        if not isinstance(self.campaign, Campaign):
            raise ContractError("package requires a campaign reference")
        _currency(self.currency)
        _amount(self.budget_minor)
        object.__setattr__(self, "candidates", claim_set(self.candidates))
        if (len(self.candidates) > 14 or not isinstance(self.priorities, tuple)
                or len(self.priorities) > len(Placement) or any(not isinstance(row, Priority) for row in self.priorities)
                or len({row.placement for row in self.priorities}) != len(self.priorities)):
            raise ContractError("comparison requires at most 14 distinct candidates and one weight per placement kind")
        object.__setattr__(self, "priorities", tuple(sorted(self.priorities, key=lambda row: row.placement)))

    def to_wire(self):
        return {"schema_version": "1", "campaign": self.campaign.to_wire(), "currency": self.currency,
                "budget_minor": self.budget_minor, "candidates": [asdict(claim) for claim in self.candidates],
                "priorities": [asdict(row) for row in self.priorities]}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        return cls(Campaign.parse(raw["campaign"]), raw["currency"], raw["budget_minor"],
                   _tuple(raw["candidates"], Claim.parse, 14), _tuple(raw["priorities"], Priority.parse, len(Placement)))


@dataclass(frozen=True, slots=True)
class Line:
    claim: Claim
    slot: Slot
    pool: Pool
    rate: Rate
    clearance_digest: str
    priority: int

    def __post_init__(self):
        if (not isinstance(self.claim, Claim) or not isinstance(self.slot, Slot) or not isinstance(self.pool, Pool)
                or not isinstance(self.rate, Rate) or not self.rate.resolved
                or (self.claim.slot, self.claim.revision) != (self.slot.id, self.slot.revision)
                or (self.rate.slot, self.rate.slot_revision) != (self.slot.id, self.slot.revision)
                or self.pool.surface is not self.slot.placement.surface):
            raise ContractError("invalid priced placement")
        _digest(self.clearance_digest)
        _integer(self.priority, 100)

    @property
    def total(self):
        return self.claim.units * self.rate.fee_minor

    @property
    def commission(self):
        return (self.total * self.rate.sales_commission_bps + 5000) // 10_000

    @property
    def contribution(self):
        rate = self.rate
        return self.total - self.claim.units * (
            rate.production_minor + rate.rights_minor + rate.talent_minor + rate.opportunity_minor
        ) - self.commission

    def to_wire(self):
        return {"claim": asdict(self.claim), "slot": self.slot.to_wire(), "pool": asdict(self.pool),
                "rate": self.rate.to_wire(), "clearance_digest": self.clearance_digest, "priority": self.priority}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, set(cls.__dataclass_fields__))
        return cls(Claim.parse(raw["claim"]), Slot.parse(raw["slot"]), Pool.parse(raw["pool"]), Rate.parse(raw["rate"]),
                   raw["clearance_digest"], raw["priority"])


def _kind(surfaces):
    if len(surfaces) == 2:
        return PackageKind.COMBINED
    return PackageKind.CHANNEL if Surface.CHANNEL in surfaces else PackageKind.PLATFORM


@dataclass(frozen=True, slots=True)
class Option:
    request: Request
    kind: PackageKind
    generation: int
    lines: tuple[Line, ...]
    priced_at: datetime
    expires_at: datetime

    def __post_init__(self):
        _integer(self.generation, 2**53 - 1)
        if (not isinstance(self.request, Request) or not isinstance(self.kind, PackageKind)
                or not isinstance(self.lines, tuple) or not 1 <= len(self.lines) <= 14
                or any(not isinstance(row, Line) for row in self.lines)
                or len({row.slot.id for row in self.lines}) != len(self.lines)
                or not {row.claim for row in self.lines} <= set(self.request.candidates)
                or {row.rate.currency for row in self.lines} != {self.request.currency}
                or self.kind is not _kind({row.pool.surface for row in self.lines})
                or self.request.budget_minor is None
                or sum(row.total for row in self.lines) > self.request.budget_minor
                or sum(row.contribution for row in self.lines) < 0
                or _stamp(self.priced_at) >= _stamp(self.expires_at)):
            raise ContractError("invalid sponsorship package option")
        object.__setattr__(self, "priced_at", _utc(self.priced_at))
        object.__setattr__(self, "expires_at", _utc(self.expires_at))
        object.__setattr__(self, "lines", tuple(sorted(self.lines, key=lambda row: row.slot.id)))

    @property
    def claims(self):
        return tuple(row.claim for row in self.lines)

    def to_wire(self):
        return {"schema_version": "1", "request": self.request.to_wire(), "kind": self.kind.value,
                "generation": self.generation, "lines": [row.to_wire() for row in self.lines],
                "priced_at": _stamp(self.priced_at), "expires_at": _stamp(self.expires_at)}

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        return cls(Request.parse(raw["request"]), _enum(PackageKind, raw["kind"]), raw["generation"],
                   _tuple(raw["lines"], Line.parse, 14), _instant(raw["priced_at"]), _instant(raw["expires_at"]))

    @property
    def digest(self):
        return fingerprint(self.to_wire())


@dataclass(frozen=True, slots=True)
class AudienceRecord:
    id: str
    pool: Pool
    period: Window
    metric: Metric
    count: int
    audience_group: str
    evidence: EvidenceRef

    def __post_init__(self):
        _ids(self.id, self.audience_group)
        _integer(self.count, 10**12, 0)
        if not isinstance(self.pool, Pool) or not isinstance(self.period, Window) or not isinstance(self.metric, Metric):
            raise ContractError("invalid historical measurement")
        _ref(self.evidence)


@dataclass(frozen=True, slots=True)
class Comparison:
    options: tuple[Option, ...]
    issues: tuple[tuple[str, str], ...]

    def to_wire(self):
        return {"schema_version": "1", "kind": "private_sponsorship_comparison",
                "options": [{"option": row.to_wire(), "economics": totals(row.lines)} for row in self.options],
                "issues": [{"candidate": key, "reason": code} for key, code in self.issues]}


def totals(lines):
    direct = {name: sum(row.claim.units * getattr(row.rate, f"{name}_minor") for row in lines)
              for name in ("production", "rights", "talent", "opportunity")}
    amount = sum(row.total for row in lines)
    commission = sum(row.commission for row in lines)
    total_cost = sum(direct.values()) + commission
    margin = amount - total_cost
    return {**{f"{key}_minor": value for key, value in direct.items()}, "price_minor": amount,
            "sales_commission_minor": commission, "total_cost_minor": total_cost, "contribution_minor": margin,
            "margin_bps": margin * 10_000 // amount if amount else None,
            "negative_margin_placements": [row.slot.id for row in lines if row.contribution < 0]}


class Packages:
    """Compare finite sets of eligible, exact-price placements and recheck them at handoff."""

    def __init__(self, inventory: Inventory, *, rate_source, authorize, evidence_current, campaign_current,
                 verify_proposal, reconcile_economics=None, audience_source=lambda *_: (),
                 verify_audience=lambda *_: False, clock=lambda: datetime.now(timezone.utc)):
        self.inventory, self.rate_source, self.authorize = inventory, rate_source, authorize
        self.evidence_current, self.campaign_current, self.verify_proposal = evidence_current, campaign_current, verify_proposal
        self.reconcile_economics, self.audience_source, self.verify_audience = reconcile_economics, audience_source, verify_audience
        self.clock = clock

    def _authorize(self, scope, request, access):
        if (not isinstance(scope, Scope) or not isinstance(request, Request) or scope.tenant != request.campaign.tenant
                or not _yes(self.authorize, scope, request.campaign, access)
                or not _yes(self.campaign_current, scope, request)):
            raise InventoryDenied()

    def _current(self, scope, *refs):
        return all(_yes(self.evidence_current, scope, ref) for ref in refs)

    def _rates(self, scope, request):
        try:
            rows = self.rate_source(scope, request.campaign)
        except Exception:
            raise InventoryDenied() from None
        if not isinstance(rows, tuple) or len(rows) > 10_000 or any(not isinstance(row, Rate) for row in rows):
            raise InventoryDenied()
        groups = defaultdict(list)
        for row in rows:
            groups[row.slot].append(row)
        return groups

    def _line(self, scope, request, preview: Preview, rates, claim, now):
        if claim not in preview.approvals:
            return None, preview.problems.get(claim.slot, "placement_unavailable")
        available = rates.get(claim.slot, ())
        if not available:
            return None, "rate_unavailable"
        latest_revision = max(row.revision for row in available)
        latest = tuple(row for row in available if row.revision == latest_revision)
        if len(set(latest)) != 1:
            return None, "conflicting_rate_revisions"
        rate = latest[0]
        if (rate.slot_revision != claim.revision or not rate.validity.starts_at <= now < rate.validity.ends_at
                or not self._current(scope, rate.evidence, rate.disclosure_evidence)):
            return None, "rate_stale"
        if rate.currency != request.currency:
            return None, "currency_conversion_unavailable"
        if not rate.resolved:
            return None, "costs_or_price_unconfirmed"
        slot = preview.slots[claim.slot]
        weight = next((row.weight for row in request.priorities if row.placement is slot.placement), 1)
        return Line(claim, slot, preview.policies[slot.pool_id].pool, rate, preview.approvals[claim].digest, weight), None

    def _reconciled(self, scope, option):
        if self.reconcile_economics is None:
            return True
        local = totals(option.lines)
        try:
            reported = self.reconcile_economics(scope, option, local)
        except Exception:
            return False
        return reported == local["contribution_minor"] and type(reported) is int

    def compare(self, scope, request: Request) -> Comparison:
        self._authorize(scope, request, PackageAccess.COMPARE)
        if request.budget_minor is None:
            return Comparison((), (("request", "budget_unconfirmed"),))
        preview = self.inventory.preview(scope, request.campaign, request.candidates)
        rates = self._rates(scope, request)
        now = _utc(self.clock())
        candidates, issues, best = [], [], {}
        for claim in request.candidates:
            line, reason = self._line(scope, request, preview, rates, claim, now)
            if reason:
                issues.append((claim.slot, reason))
            else:
                candidates.append(line)
                if line.contribution < 0:
                    issues.append((claim.slot, "negative_placement_margin"))
        blocked = set()

        def search(index, selected, price, contribution, score):
            if selected:
                surfaces = {row.pool.surface for row in selected}
                kind = _kind(surfaces)
                order = (-score, -contribution, price, tuple(row.slot.id for row in selected))
                if contribution >= 0 and (kind not in best or order < best[kind][0]):
                    best[kind] = order, selected
            for offset in range(index, len(candidates)):
                row = candidates[offset]
                together = (*selected, row)
                if price + row.total > request.budget_minor:
                    blocked.add("over_budget")
                    continue
                problem = preview.problem(tuple(line.claim for line in together))
                if problem is not None:
                    blocked.add(problem)
                    continue
                search(offset + 1, together, price + row.total, contribution + row.contribution,
                       score + row.priority * row.claim.units)

        search(0, (), 0, 0, 0)
        issues.extend(("comparison", reason) for reason in sorted(blocked))
        result = []
        for kind in PackageKind:
            if kind not in best:
                issues.append((kind.value, "no_feasible_option"))
                continue
            lines = best[kind][1]
            expires_at = min(*(row.rate.validity.ends_at for row in lines),
                             *(row.slot.window.starts_at for row in lines),
                             *(preview.approvals[row.claim].expires_at for row in lines))
            option = Option(request, kind, preview.generation, lines, now, expires_at)
            current = self.inventory.preview(scope, request.campaign, option.claims)
            if self._validate(scope, option, current, PackageAccess.COMPARE):
                result.append(option)
            else:
                issues.append((kind.value, "commercial_reconciliation_required"))
        self._authorize(scope, request, PackageAccess.COMPARE)
        return Comparison(tuple(result), tuple(issues))

    def _validate(self, scope, option, preview, access):
        self._authorize(scope, option.request, access)
        now = _utc(self.clock())
        if (now < option.priced_at or now >= option.expires_at
                or preview.generation != option.generation or preview.problem(option.claims)):
            return False
        rates = self._rates(scope, option.request)
        if any(option.expires_at > min(row.rate.validity.ends_at, row.slot.window.starts_at,
                                       preview.approvals[row.claim].expires_at) for row in option.lines):
            return False
        return all(
            self._line(scope, option.request, preview, rates, row.claim, now)[0] == row for row in option.lines
        ) and self._reconciled(scope, option)

    def _audience(self, scope, option, now):
        try:
            data = self.audience_source(scope, option.request.campaign)
        except Exception:
            return [], False
        if not isinstance(data, tuple) or len(data) > 10_000:
            return [], False
        pools = {row.pool for row in option.lines}
        by_id = defaultdict(set)
        for item in data:
            if isinstance(item, AudienceRecord):
                by_id[item.id].add(item)
        accepted, overlaps = [], any(len(rows) != 1 for rows in by_id.values())
        for _, observed in sorted(by_id.items()):
            if len(observed) != 1:
                continue
            row = next(iter(observed))
            if (row.pool not in pools or row.period.ends_at > now or row.evidence.classification is not Visibility.PUBLIC
                    or row.metric is Metric.PLAYBACK_SECONDS and row.pool.surface is not Surface.CHANNEL
                    or row.metric is Metric.PAGE_RENDERS and row.pool.surface is not Surface.PLATFORM
                    or not self._current(scope, row.evidence) or not _yes(self.verify_audience, scope, row)):
                continue
            if any(row.id == item.id or row.pool == item.pool and row.metric is item.metric
                   and row.period.overlaps(item.period) for item in accepted):
                overlaps = True
                continue
            if any(row.pool != item.pool and row.period.overlaps(item.period)
                   and (row.audience_group == item.audience_group or row.metric is item.metric) for item in accepted):
                overlaps = True
            accepted.append(row)
        return accepted, overlaps

    def client_draft(self, scope, option: Option, *, held_bundle=None):
        self._authorize(scope, option.request, PackageAccess.CLIENT_DRAFT)
        preview = self.inventory.preview(scope, option.request.campaign, option.claims, own_bundle=held_bundle,
                                         proposal_digest=option.digest if held_bundle else None)
        if not self._validate(scope, option, preview, PackageAccess.CLIENT_DRAFT):
            raise InventoryConflict("sponsorship proposal needs fresh pricing or clearance")
        historical, possible_overlap = self._audience(scope, option, _utc(self.clock()))
        verified_history = tuple(row for row in historical if _yes(self.verify_audience, scope, row))
        current = self.inventory.preview(scope, option.request.campaign, option.claims, own_bundle=held_bundle,
                                         proposal_digest=option.digest if held_bundle else None)
        if not self._validate(scope, option, current, PackageAccess.CLIENT_DRAFT):
            raise InventoryConflict("sponsorship proposal needs fresh pricing or clearance")
        observed = [
            {"metric": row.metric.value, "count": row.count, "pool": asdict(row.pool), "period": row.period.to_wire(),
             "citations": citations((row.evidence,))}
            for row in verified_history if self._current(scope, row.evidence)
        ]
        self._authorize(scope, option.request, PackageAccess.CLIENT_DRAFT)
        return {
            "schema_version": "1", "kind": "sponsorship_draft_for_human_review", "package": option.kind.value,
            "currency": option.request.currency,
            "flat_fee_minor": sum(row.total for row in option.lines), "expires_at": _stamp(option.expires_at),
            "deliverables": [{
                "placement": row.slot.placement.value, "edition": row.slot.edition, "surface": row.pool.surface.value,
                "location": row.pool.location, "territory": row.pool.territory, "window": row.slot.window.to_wire(),
                "placement_units": row.claim.units, "seconds_per_unit": row.slot.duration_seconds or None,
                "disclosure": row.slot.disclosure, "flat_fee_minor": row.total, "review_if_missed": row.rate.remedy.value,
                "citations": citations((row.rate.disclosure_evidence,)),
            } for row in option.lines],
            "historical_measurements": observed, "historical_measurements_may_overlap": bool(observed and possible_overlap),
        }

    def _reviewed(self, scope, option, access, review):
        return self._current(scope, review) and _yes(self.verify_proposal, scope, option.digest, access, review)

    def reserve(self, scope, option: Option, bundle_id, expires_at, review: EvidenceRef):
        self._authorize(scope, option.request, PackageAccess.HOLD)
        _ref(review)
        if not self._reviewed(scope, option, PackageAccess.HOLD, review):
            raise InventoryDenied()
        return self.inventory.reserve(
            scope, option.request.campaign, bundle_id, option.claims, min(_utc(expires_at), option.expires_at),
            generation=option.generation, proposal_digest=option.digest,
            validate=lambda preview: self._validate(scope, option, preview, PackageAccess.HOLD)
            and self._reviewed(scope, option, PackageAccess.HOLD, review),
        )

    def approve(self, scope, option: Option, bundle_id, version, review: EvidenceRef):
        self._authorize(scope, option.request, PackageAccess.APPROVE)
        _ref(review)
        if not self._reviewed(scope, option, PackageAccess.APPROVE, review):
            raise InventoryDenied()
        stored = self.inventory.get(scope, option.request.campaign, bundle_id)
        if stored["proposal_digest"] != option.digest:
            raise InventoryConflict("approval requires the held package")
        return self.inventory.change(
            scope, option.request.campaign, bundle_id, version, Access.APPROVE, review,
            validate=lambda preview: self._validate(scope, option, preview, PackageAccess.APPROVE)
            and self._reviewed(scope, option, PackageAccess.APPROVE, review),
        )
