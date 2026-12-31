"""Offline commercial scenarios using integer minor units and basis points."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from types import MappingProxyType

from ..contracts import ContractError, _wire_object, opaque_id, require_version


BPS = 10_000
CURRENCIES = MappingProxyType({
    "AUD": 2, "CAD": 2, "CHF": 2, "EUR": 2, "GBP": 2, "JPY": 0, "USD": 2,
    "KRW": 0, "BHD": 3, "KWD": 3, "TND": 3,
})
_COST_KINDS = ("creator", "rights", "production", "support")
_MARKET = ("opportunities", "conversion_bps", "price_minor")
INPUTS = frozenset({
    *_MARKET, "delivery_bps", "work_incurred_bps", "commission_bps", "cancellation_fee_bps",
    "refund_bps", "chargeback_bps", "payment_fee_bps", "payment_fee_per_order_minor",
    "chargeback_fee_minor",
    *(f"{kind}_{suffix}" for kind in _COST_KINDS for suffix in (
        "fixed_minor", "per_order_minor", "per_full_delivery_minor", "net_receipts_bps",
    )),
})


class Offer(StrEnum):
    BOOKING_REPRESENTATION = "booking_representation"
    COMMISSIONED_AV = "commissioned_av"
    SPONSORED_BROADCAST = "sponsored_broadcast"
    BRAND_FESTIVAL_PARTNERSHIP = "brand_festival_partnership"
    PROMOTED_PROJECT_EVENT = "promoted_project_event"
    LICENSED_DIGITAL_ASSET = "licensed_digital_asset"
    PREMIUM_SUBSCRIPTION = "premium_subscription"
    CORPORATE_PRODUCTION = "corporate_production"
    EDUCATION_SERVICES = "education_services"


class Recognition(StrEnum):
    PRINCIPAL = "principal"
    AGENT = "agent"


class Delivery(StrEnum):
    PLANNED = "planned"
    COMPLETE = "complete"
    PARTIAL = "partial"
    CANCELLED = "cancelled"


class Rights(StrEnum):
    UNKNOWN = "unknown"
    CLEARED_FOR_SCENARIO = "cleared_for_scenario"
    REVOKED = "revoked"


class SponsorConflict(StrEnum):
    NOT_APPLICABLE = "not_applicable"
    REVIEWED_CLEAR = "reviewed_clear"
    OPEN = "open"


class SourceKind(StrEnum):
    SYNTHETIC = "synthetic"
    ASSUMPTION = "assumption"
    REVIEWED = "reviewed"


def iso_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() == value:
            return parsed
    except (ValueError, TypeError):
        pass
    raise ContractError("commercial dates must use YYYY-MM-DD")


def _max_value(name: str) -> int:
    if name.endswith("_bps"):
        return BPS
    if name == "opportunities":
        return 10**9
    return 10**12


@dataclass(frozen=True, slots=True)
class Source:
    kind: SourceKind
    reference: str
    revision: str
    effective_on: date

    def __post_init__(self):
        opaque_id(self.reference, "assumption reference")
        opaque_id(self.revision, "assumption revision")
        if not isinstance(self.kind, SourceKind) or type(self.effective_on) is not date:
            raise ContractError("invalid assumption source")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"kind", "reference", "revision", "effective_on"})
        try:
            return cls(SourceKind(raw["kind"]), raw["reference"], raw["revision"],
                       iso_date(raw["effective_on"]))
        except (ValueError, TypeError):
            raise ContractError("invalid assumption source") from None

    def to_wire(self):
        return {"kind": self.kind.value, "reference": self.reference, "revision": self.revision,
                "effective_on": self.effective_on.isoformat()}


@dataclass(frozen=True, slots=True)
class Estimate:
    value: int
    source_id: str

    def __post_init__(self):
        opaque_id(self.source_id, "estimate source")
        if type(self.value) is not int or not 0 <= self.value <= 10**12:
            raise ContractError("estimates require nonnegative integers")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"value", "source_id"})
        return cls(raw["value"], raw["source_id"])

    def to_wire(self):
        return {"value": self.value, "source_id": self.source_id}


@dataclass(frozen=True, slots=True)
class Scenario:
    scenario_id: str
    offer: Offer
    recognition: Recognition
    delivery: Delivery
    rights: Rights
    sponsor_conflict: SponsorConflict
    currency: str
    as_of: date
    period_start: date
    period_end: date
    unit: str
    sources: Mapping[str, Source]
    inputs: Mapping[str, Estimate | None]

    def __post_init__(self):
        opaque_id(self.scenario_id, "scenario identifier")
        opaque_id(self.unit, "commercial unit")
        if not (
            isinstance(self.offer, Offer) and isinstance(self.recognition, Recognition)
            and isinstance(self.delivery, Delivery) and isinstance(self.rights, Rights)
            and isinstance(self.sponsor_conflict, SponsorConflict)
            and isinstance(self.currency, str) and self.currency in CURRENCIES
            and all(type(value) is date for value in (self.as_of, self.period_start, self.period_end))
            and self.period_start < self.period_end
            and isinstance(self.sources, Mapping) and isinstance(self.inputs, Mapping)
            and self.inputs.keys() == INPUTS
        ):
            raise ContractError("invalid commercial scenario")
        for key, source in self.sources.items():
            opaque_id(key, "assumption source ID")
            if not isinstance(source, Source):
                raise ContractError("invalid assumption source")
        for name, estimate in self.inputs.items():
            if estimate is not None and (
                not isinstance(estimate, Estimate) or estimate.source_id not in self.sources
                or estimate.value > _max_value(name)
            ):
                raise ContractError(f"invalid scenario input {name}")
        delivery = self.inputs["delivery_bps"]
        if delivery is not None:
            value = delivery.value
            if (
                (self.delivery is Delivery.COMPLETE and value != BPS)
                or (self.delivery is Delivery.CANCELLED and value != 0)
                or (self.delivery is Delivery.PARTIAL and not 0 < value < BPS)
            ):
                raise ContractError("billable delivery fraction conflicts with scenario outcome")
        cancellation = self.inputs["cancellation_fee_bps"]
        if self.delivery is not Delivery.CANCELLED and cancellation is not None and cancellation.value:
            raise ContractError("retained cancellation fees require a cancelled scenario")
        object.__setattr__(self, "sources", MappingProxyType(dict(self.sources)))
        object.__setattr__(self, "inputs", MappingProxyType(dict(self.inputs)))

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        states = {
            "offer": Offer, "recognition": Recognition, "delivery": Delivery, "rights": Rights,
            "sponsor_conflict": SponsorConflict,
        }
        try:
            if not isinstance(raw["sources"], Mapping) or not isinstance(raw["inputs"], Mapping):
                raise ContractError("invalid assumptions or sources")
            return cls(
                **{name: enum(raw[name]) for name, enum in states.items()},
                **{name: iso_date(raw[name]) for name in ("as_of", "period_start", "period_end")},
                scenario_id=raw["scenario_id"], currency=raw["currency"], unit=raw["unit"],
                sources={key: Source.parse(value) for key, value in raw["sources"].items()},
                inputs={key: Estimate.parse(value) if value is not None else None
                        for key, value in raw["inputs"].items()},
            )
        except (ValueError, TypeError) as error:
            if isinstance(error, ContractError):
                raise
            raise ContractError("invalid commercial scenario") from None

    def to_wire(self):
        return {
            "schema_version": "1", **self.coordinates(),
            "scenario_id": self.scenario_id, "offer": self.offer.value, "recognition": self.recognition.value,
            "delivery": self.delivery.value, "rights": self.rights.value, "sponsor_conflict": self.sponsor_conflict.value,
            "unit": self.unit, "sources": {key: source.to_wire() for key, source in self.sources.items()},
            "inputs": {name: estimate.to_wire() if estimate is not None else None
                       for name, estimate in self.inputs.items()},
        }

    def coordinates(self):
        return {
            "currency": self.currency, "as_of": self.as_of.isoformat(), "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
        }

    def value(self, name):
        item = self.inputs[name]
        if item is not None and self.sources[item.source_id].effective_on <= self.as_of:
            return item.value
        return None


def _multiply(left, right):
    if left == 0 or right == 0:
        return 0
    return left * right if left is not None and right is not None else None


def _basis(value, bps):
    product = _multiply(value, bps)
    return (product + BPS // 2) // BPS if product is not None else None


def _sum(*values):
    return sum(values) if all(value is not None for value in values) else None


def _difference(left, right):
    return left - right if left is not None and right is not None else None


def _ceil(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


def _payment_lines(scenario: Scenario) -> dict:
    price = scenario.value("price_minor")
    delivery = scenario.value("cancellation_fee_bps" if scenario.delivery is Delivery.CANCELLED else "delivery_bps")
    billable = _basis(price, delivery)
    refunded = _basis(billable, scenario.value("refund_bps"))
    after_refund = _difference(billable, refunded)
    chargebacks = _basis(after_refund, scenario.value("chargeback_bps"))
    net = _difference(after_refund, chargebacks)
    if scenario.recognition is Recognition.AGENT:
        revenue = _basis(net, scenario.value("commission_bps"))
        pass_through = _difference(net, revenue)
    else:
        revenue, pass_through = net, 0
    variable_fee = _basis(price, scenario.value("payment_fee_bps"))
    dispute_fee = 0 if after_refund == 0 else _basis(
        scenario.value("chargeback_fee_minor"), scenario.value("chargeback_bps")
    )
    return {
        "gross_customer_receipts": price,
        "delivery_refunds": _difference(price, billable),
        "other_refunds": refunded,
        "chargebacks": chargebacks,
        "net_customer_receipts": net,
        "creator_pass_through": pass_through,
        "recognized_revenue": revenue,
        "payment_fees": 0 if price == 0 else _sum(
            variable_fee, scenario.value("payment_fee_per_order_minor"), dispute_fee
        ),
    }


def _variable_cost(scenario, category, net):
    return _sum(
        scenario.value(f"{category}_per_order_minor"),
        _basis(scenario.value(f"{category}_per_full_delivery_minor"), scenario.value("work_incurred_bps")),
        _basis(net, scenario.value(f"{category}_net_receipts_bps")),
    )


def _break_even(fixed, unit_contribution, conversion):
    if fixed is None or unit_contribution is None:
        return {"status": "unknown", "orders": None, "opportunities": None, "opportunity_status": "unknown"}
    if unit_contribution <= 0:
        return {"status": "nonpositive_unit_contribution", "orders": None, "opportunities": None,
                "opportunity_status": "unreachable"}
    orders = _ceil(fixed, unit_contribution)
    if orders == 0:
        opportunities, state = 0, "calculated"
    elif conversion is None:
        opportunities, state = None, "unknown"
    elif conversion == 0:
        opportunities, state = None, "zero_conversion"
    else:
        opportunities, state = _ceil(orders * BPS, conversion), "calculated"
    return {"status": "calculated", "orders": orders, "opportunities": opportunities, "opportunity_status": state}


def _margin(contribution, revenue):
    if contribution is None or revenue is None or revenue == 0:
        return None
    magnitude = (abs(contribution) * BPS + revenue // 2) // revenue
    return -magnitude if contribution < 0 else magnitude


def _unknowns(scenario):
    inactive = {"commission_bps"} if scenario.recognition is Recognition.PRINCIPAL else set()
    inactive.add("delivery_bps" if scenario.delivery is Delivery.CANCELLED else "cancellation_fee_bps")
    return {
        name: "no_estimate" if scenario.inputs[name] is None else "source_after_valuation"
        for name in sorted(INPUTS - inactive) if scenario.value(name) is None
    }


def _review(scenario, unknown, contribution):
    blockers = []
    if scenario.rights is not Rights.CLEARED_FOR_SCENARIO:
        blockers.append("rights_revoked" if scenario.rights is Rights.REVOKED else "rights_unconfirmed")
    if scenario.sponsor_conflict is SponsorConflict.OPEN or (
        scenario.offer in {Offer.SPONSORED_BROADCAST, Offer.BRAND_FESTIVAL_PARTNERSHIP}
        and scenario.sponsor_conflict is not SponsorConflict.REVIEWED_CLEAR
    ):
        blockers.append("sponsor_conflict_review_required")
    if unknown:
        blockers.append("assumptions_unresolved")
    if contribution is not None and contribution < 0:
        blockers.append("negative_contribution")
    if scenario.delivery is Delivery.CANCELLED:
        blockers.append("cancelled")
    return {"status": "hold_for_review" if blockers else "review_only", "blockers": blockers}


def evaluate(scenario: Scenario) -> dict:
    """Calculate an auditable projection. This function has no transaction capability."""
    if not isinstance(scenario, Scenario):
        raise ContractError("expected a commercial scenario")
    s = scenario
    opportunity_product = _multiply(s.value("opportunities"), s.value("conversion_bps"))
    orders = opportunity_product // BPS if opportunity_product is not None else None
    unit = _payment_lines(s)
    types = {kind: _variable_cost(s, kind, unit["net_customer_receipts"]) for kind in _COST_KINDS}
    fixed = {kind: s.value(f"{kind}_fixed_minor") for kind in _COST_KINDS}
    unit_variable = _sum(unit["payment_fees"], *types.values())
    unit_contribution = _difference(unit["recognized_revenue"], unit_variable)
    cash = {name: _multiply(value, orders) for name, value in unit.items()}
    cost_lines = {
        kind: {"fixed": fixed[kind], "variable": _multiply(types[kind], orders),
               "total": _sum(fixed[kind], _multiply(types[kind], orders))}
        for kind in _COST_KINDS
    }
    cost_lines["payment"] = {"fixed": 0, "variable": cash["payment_fees"], "total": cash["payment_fees"]}
    total_direct = _sum(*(line["total"] for line in cost_lines.values()))
    contribution = _difference(cash["recognized_revenue"], total_direct)
    unknown = _unknowns(s)
    return {
        "schema_version": "1", **s.coordinates(), "minor_unit_exponent": CURRENCIES[s.currency],
        "scenario_id": s.scenario_id, "offer": s.offer.value, "recognition": s.recognition.value,
        "delivery": s.delivery.value, "unit": s.unit, "projected_orders": orders,
        "cash_minor": cash, "direct_costs_minor": cost_lines, "total_direct_costs_minor": total_direct,
        "creator_total_minor": _sum(cash["creator_pass_through"], cost_lines["creator"]["total"]),
        "unit_contribution_minor": unit_contribution, "contribution_minor": contribution,
        "contribution_margin_bps": _margin(contribution, cash["recognized_revenue"]),
        "break_even": _break_even(_sum(*fixed.values()), unit_contribution, s.value("conversion_bps")),
        "unknown_inputs": unknown, "review": _review(s, unknown, contribution),
        "assumptions": s.to_wire(),
    }


def compare(baseline: Scenario, alternatives: Iterable[Scenario]) -> dict:
    base = evaluate(baseline)
    comparisons, seen = [], {baseline.scenario_id}
    for candidate in alternatives:
        if (
            not isinstance(candidate, Scenario) or candidate.coordinates() != baseline.coordinates()
            or candidate.scenario_id in seen
        ):
            raise ContractError("comparison requires unique scenarios in the same currency, dates and period")
        seen.add(candidate.scenario_id)
        result = evaluate(candidate)
        comparisons.append({
            "scenario": result,
            "contribution_delta_minor": _difference(result["contribution_minor"], base["contribution_minor"]),
            "creator_total_delta_minor": _difference(result["creator_total_minor"], base["creator_total_minor"]),
            "break_even_orders_delta": _difference(result["break_even"]["orders"], base["break_even"]["orders"])
            if candidate.unit == baseline.unit else None,
        })
    return {"schema_version": "1", "baseline": base, "comparisons": comparisons}


def sensitivity(scenario: Scenario, parameter: str, values: Iterable[Estimate | None]) -> dict:
    if parameter not in INPUTS:
        raise ContractError("unknown sensitivity parameter")
    prefix = "sweep" if scenario.scenario_id.startswith("sensitivity-") else "sensitivity"
    trials = (
        replace(scenario, scenario_id=f"{prefix}-{number}",
                inputs={**scenario.inputs, parameter: value})
        for number, value in enumerate(values, 1)
    )
    return {"schema_version": "1", "parameter": parameter, **compare(scenario, trials)}
