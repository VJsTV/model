"""Auditable Decimal operating scenarios with dated, optional unit rates."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, Decimal
from typing import ClassVar

from ..contracts import ContractError, opaque_id, require_version
from .capacity import amount, currency_code

ZERO = Decimal(0)
_RATE_KEYS = frozenset({"energy_kwh","inference_hardware_month","analysis_hardware_month","encoding_hardware_month",
    "inference_rented_hour","analysis_rented_hour","encoding_rented_hour","egress_gb","storage_gb_month",
    "inference_hardware_purchase","analysis_hardware_purchase","encoding_hardware_purchase",
    "web_control_hour","operator_hour"})


def _fields(raw, names):
    if not isinstance(raw,dict) or raw.keys() != set(names):
        raise ContractError("invalid scenario fields")


def _date(value):
    if not isinstance(value,str):
        raise ContractError("scenario date required")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ContractError("expected ISO date")
    return parsed


def _round_up(value, unit):
    return (value / unit).to_integral_value(rounding=ROUND_CEILING) * unit


@dataclass(frozen=True, slots=True)
class Rate:
    currency: str
    effective_on: date
    reference: str
    price: Decimal

    @classmethod
    def parse(cls, raw):
        _fields(raw,cls.__dataclass_fields__)
        return cls(currency_code(raw["currency"]),_date(raw["effective_on"]),
                   opaque_id(raw["reference"],"rate reference"),amount(raw["price"]))


@dataclass(frozen=True, slots=True)
class Compute:
    mode: str
    workers: int
    active_watts: Decimal | None
    idle_watts: Decimal | None
    amortization_months: Decimal | None

    @classmethod
    def parse(cls, raw):
        _fields(raw,cls.__dataclass_fields__)
        if raw["mode"] not in ("local","rented") or type(raw["workers"]) is not int or not 1 <= raw["workers"] <= 1024:
            raise ContractError("invalid compute allocation")
        active, idle = (None if raw[name] is None else amount(raw[name]) for name in ("active_watts","idle_watts"))
        lifetime = None if raw["amortization_months"] is None else amount(raw["amortization_months"], positive=True)
        if raw["mode"] == "rented" and (active is not None or idle is not None or lifetime is not None):
            raise ContractError("rented rate already includes equipment and energy")
        if active is not None and idle is not None and active < idle:
            raise ContractError("active power must be at least idle power")
        return cls(raw["mode"],raw["workers"],active,idle,lifetime)


def _mult(quantity, price):
    return ZERO if quantity == 0 else None if quantity is None or price is None else quantity * price


def _wire_decimal(value):
    return None if value is None else format(value,"f")


@dataclass(frozen=True, slots=True)
class Scenario:
    scenario_id: str
    currency: str
    as_of: date
    quantities: dict[str, Decimal | None]
    compute: dict[str, Compute]
    rates: dict[str, Rate | None]

    MEASURES: ClassVar[frozenset[str]] = frozenset({"period_days","requests","retry_requests","input_tokens_per_request",
        "output_tokens_per_request","seconds_per_request","analysis_frames","analysis_frames_per_second",
        "channels","hours_per_channel","retry_channel_hours","channels_per_encoder","viewer_event_minutes",
        "full_viewers","partial_viewer_minutes","delivery_mbps","daily_ingest_gb","retention_days","storage_copies",
        "storage_rounding_gb","delivery_rounding_gb","web_control_hours","operator_hours"})
    OPTIONAL: ClassVar[frozenset[str]] = frozenset({"seconds_per_request","analysis_frames_per_second",
        "channels_per_encoder","delivery_mbps","input_tokens_per_request","output_tokens_per_request"})

    @classmethod
    def parse(cls, raw):
        _fields(raw,{"schema_version","scenario_id","currency","as_of","quantities","compute","rates"})
        require_version(raw["schema_version"])
        currency = currency_code(raw["currency"])
        quantities = raw["quantities"]
        _fields(quantities,cls.MEASURES)
        measures = {key:None if value is None and key in cls.OPTIONAL else amount(value,positive=key in (
            "period_days","storage_copies","storage_rounding_gb","delivery_rounding_gb","seconds_per_request",
            "analysis_frames_per_second","channels_per_encoder")) for key,value in quantities.items()}
        for field in ("requests","retry_requests","analysis_frames","channels","full_viewers","storage_copies"):
            if measures[field] != measures[field].to_integral_value():
                raise ContractError("whole request, frame, channel or viewer count required")
        if measures["hours_per_channel"] > 24 * measures["period_days"]:
            raise ContractError("channel hours exceed period")
        _fields(raw["compute"],{"inference","video_analysis","broadcast_encoding"})
        compute = {key:Compute.parse(value) for key,value in raw["compute"].items()}
        raw_rates = raw["rates"]
        if not isinstance(raw_rates,dict) or not raw_rates.keys() <= _RATE_KEYS:
            raise ContractError("unknown scenario rate")
        rates = {key:Rate.parse(value) if value is not None else None for key,value in raw_rates.items()}
        if any(rate.currency != currency for rate in rates.values() if rate is not None):
            raise ContractError("scenario currency mismatch")
        return cls(opaque_id(raw["scenario_id"],"scenario ID"),currency,_date(raw["as_of"]),measures,compute,rates)

    def _rate(self, key):
        rate = self.rates.get(key)
        return rate if rate is not None and rate.effective_on <= self.as_of else None

    def _line(self, title, quantity, unit, key, *, rate_override=None):
        rate = rate_override if rate_override is not None else self._rate(key)
        cost = _mult(quantity,rate.price if rate else None)
        return {"id":title,"unit":unit,"quantity":_wire_decimal(quantity),"rate":_wire_decimal(rate.price if rate else None),
                "rate_effective_on":rate.effective_on.isoformat() if rate else None,"rate_reference":rate.reference if rate else None,
                "cost":_wire_decimal(cost),"state":"estimated" if cost is not None else "unknown"}

    def _compute_lines(self, kind, hours, rate_prefix):
        profile = self.compute[kind]
        window = self.quantities["period_days"] * 24 * profile.workers
        capacity_state = "unknown" if hours is None else "over_allocated" if hours > window else "within_allocation"
        if profile.mode == "rented":
            lines = [self._line(kind+"_rental",hours,"worker_hours",rate_prefix+"_rented_hour")]
        else:
            energy = None
            if capacity_state == "within_allocation":
                active = _mult(hours,profile.active_watts)
                idle = _mult(window-hours,profile.idle_watts)
                if active is not None and idle is not None:
                    energy = (active + idle) / 1000
            monthly_key = rate_prefix + "_hardware_month"
            monthly = self._rate(monthly_key)
            purchase = self._rate(rate_prefix + "_hardware_purchase")
            if monthly is None and purchase is not None and profile.amortization_months is not None:
                monthly = Rate(self.currency,purchase.effective_on,purchase.reference,purchase.price / profile.amortization_months)
            lines = [self._line(kind+"_energy",energy,"kwh","energy_kwh"),self._line(kind+"_hardware",
                     window / 720,"hardware_months",monthly_key,rate_override=monthly)]
        return lines,capacity_state

    def calculate(self):
        q = self.quantities
        attempts = q["requests"] + q["retry_requests"]
        inference_hours = _mult(attempts,q["seconds_per_request"])
        if inference_hours is not None:
            inference_hours /= 3600
        analysis_hours = _scaled(q["analysis_frames"],q["analysis_frames_per_second"],3600)
        channel_hours = q["channels"] * q["hours_per_channel"]
        encoding_hours = _scaled(channel_hours+q["retry_channel_hours"],q["channels_per_encoder"],1)
        viewer_minutes = q["viewer_event_minutes"] * q["full_viewers"] + q["partial_viewer_minutes"]
        egress = _mult(viewer_minutes,q["delivery_mbps"])
        egress = None if egress is None else _round_up(egress * 60 / 8000,q["delivery_rounding_gb"])
        retained = q["daily_ingest_gb"] * q["retention_days"] * q["storage_copies"]
        storage = _round_up(retained,q["storage_rounding_gb"]) * q["period_days"] / 30
        groups = {}
        for kind,hours,rate_prefix in (("inference",inference_hours,"inference"),
                ("video_analysis",analysis_hours,"analysis"),("broadcast_encoding",encoding_hours,"encoding")):
            lines, state = self._compute_lines(kind,hours,rate_prefix)
            groups[kind] = _group(lines,worker_hours=_wire_decimal(hours),capacity_state=state)
        groups["storage_delivery"] = _group([self._line("retention",storage,"gb_months","storage_gb_month"),
                                             self._line("delivery",egress,"gb","egress_gb")])
        groups["web_control"] = _group([self._line("web_control",q["web_control_hours"],"hours","web_control_hour")])
        groups["operations"] = _group([self._line("operator",q["operator_hours"],"hours","operator_hour")])
        return {"schema_version":"1","scenario_id":self.scenario_id,"currency":self.currency,"as_of":self.as_of.isoformat(),
                "operations":{"attempts":_wire_decimal(attempts),"input_tokens":_wire_decimal(_mult(attempts,q["input_tokens_per_request"])),
                              "output_tokens":_wire_decimal(_mult(attempts,q["output_tokens_per_request"])),
                              "analysis_frames":_wire_decimal(q["analysis_frames"]),"channel_hours":_wire_decimal(channel_hours)},
                "audience_scenario":{"viewer_minutes":_wire_decimal(viewer_minutes),"delivery_gb":_wire_decimal(egress)},
                "retention":{"stored_gb_steady_state":_wire_decimal(retained),"billed_gb_months":_wire_decimal(storage)},
                "groups":groups,"estimated_total":_total([group["total"] for group in groups.values()])}


def _scaled(quantity, rate, scale):
    return ZERO if quantity == 0 else None if rate is None else quantity / (rate * scale)


def _total(values):
    return None if None in values else _wire_decimal(sum(map(Decimal,values),ZERO))


def _group(lines, **metrics):
    return {**metrics,"lines":lines,"total":_total([row["cost"] for row in lines])}
