"""Reproducible, offline broadcast architecture scenario calculations."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
from pathlib import Path


FIXTURE = Path(__file__).with_name("provider-scenarios.v1.json")


def amount(value) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise ValueError("use a nonnegative decimal amount")
    try:
        result = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("use a nonnegative decimal amount") from error
    if not result.is_finite() or result < 0:
        raise ValueError("use a nonnegative finite amount")
    return result


@dataclass(frozen=True)
class Workload:
    channels: int
    source_minutes_per_channel: int
    viewers_per_channel: int
    delivered_mbps: Decimal
    primary_retained_minutes: int
    fallback_source_minutes: int
    fallback_retained_minutes: int
    requested_replay_viewer_minutes: int
    replay_authorized: bool

    def __post_init__(self):
        counts = (
            self.channels, self.source_minutes_per_channel, self.viewers_per_channel,
            self.primary_retained_minutes, self.fallback_source_minutes,
            self.fallback_retained_minutes, self.requested_replay_viewer_minutes,
        )
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("workload counts must be nonnegative integers")
        if (
            not self.channels or not self.source_minutes_per_channel
            or self.fallback_source_minutes > self.channels * self.source_minutes_per_channel
            or self.fallback_retained_minutes > self.fallback_source_minutes
            or type(self.replay_authorized) is not bool
        ):
            raise ValueError("invalid active workload or fallback duration")
        object.__setattr__(self, "delivered_mbps", amount(self.delivered_mbps))

    def volumes(self) -> dict:
        source = self.channels * self.source_minutes_per_channel
        fallback_live = self.fallback_source_minutes * self.viewers_per_channel
        replay = self.requested_replay_viewer_minutes if self.replay_authorized else 0
        primary_live = source * self.viewers_per_channel - fallback_live
        gb_per_minute = self.delivered_mbps * Decimal("0.0075")
        return {
            "primary_source_minutes": source,
            "fallback_source_minutes": self.fallback_source_minutes,
            "primary_viewer_minutes": primary_live + replay,
            "fallback_viewer_minutes": fallback_live,
            "replay_viewer_minutes_blocked": self.requested_replay_viewer_minutes - replay,
            "primary_retained_minutes": self.primary_retained_minutes,
            "fallback_retained_minutes": self.fallback_retained_minutes,
            "primary_delivery_gb": gb_per_minute * (primary_live + replay),
            "fallback_delivery_gb": gb_per_minute * fallback_live,
        }


@dataclass(frozen=True)
class VideoRates:
    source_per_thousand: Decimal | None
    delivery_per_thousand: Decimal | None
    monthly_storage_per_thousand: Decimal | None

    def __post_init__(self):
        for name in ("source_per_thousand", "delivery_per_thousand", "monthly_storage_per_thousand"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, amount(value))

    def subtotal(self, *, source: int, viewers: int, storage: int) -> dict:
        blocks = (Decimal(storage) / 1000).to_integral_value(rounding=ROUND_CEILING)
        units = (
            ("ingest_and_encoding", Decimal(source) / 1000, self.source_per_thousand),
            ("delivery", Decimal(viewers) / 1000, self.delivery_per_thousand),
            ("monthly_storage_capacity", blocks, self.monthly_storage_per_thousand),
        )
        items = {
            name: (quantity * rate if rate is not None else (Decimal(0) if not quantity else None))
            for name, quantity, rate in units
        }
        missing = [name for name, value in items.items() if value is None]
        known = [quantity * rate for _, quantity, rate in units if quantity and rate is not None]
        return {
            "lines_usd": items,
            "documented_subtotal_usd": sum(known, start=Decimal(0)) if known or not missing else None,
            "missing_video_rates": missing,
        }


@dataclass(frozen=True)
class RouteMetrics:
    availability: Decimal
    coverage: Decimal
    startup_p95_seconds: Decimal
    latency_p95_seconds: Decimal
    recovery_p95_seconds: Decimal
    operator_minutes: Decimal

    def __post_init__(self):
        for name in (
            "availability", "coverage", "startup_p95_seconds", "latency_p95_seconds",
            "recovery_p95_seconds", "operator_minutes",
        ):
            object.__setattr__(self, name, amount(getattr(self, name)))
        if not self.availability <= self.coverage <= 1:
            raise ValueError("route availability cannot exceed observation coverage")


def review_route(
    baseline: RouteMetrics,
    candidate: RouteMetrics,
    *,
    authorized: bool,
    paired_on_target_routes: bool,
    fallback_verified: bool,
    full_cost_reviewed: bool,
    owner_approved: bool,
    minimum_coverage: Decimal,
    minimum_latency_gain_seconds: Decimal,
) -> str:
    """Compare equivalent cohorts. A review result cannot configure a route."""
    threshold = amount(minimum_coverage)
    latency_gain = amount(minimum_latency_gain_seconds)
    if not 0 < threshold <= 1 or latency_gain <= 0:
        raise ValueError("route comparison requires positive reviewed thresholds")
    if not authorized:
        return "STAY_RIGHTS_OR_TERRITORY_UNRESOLVED"
    if not paired_on_target_routes:
        return "OFFLINE_PILOT_ONLY"
    if (
        min(baseline.coverage, candidate.coverage) < threshold
        or candidate.availability < baseline.availability
        or candidate.startup_p95_seconds > baseline.startup_p95_seconds
        or candidate.recovery_p95_seconds > baseline.recovery_p95_seconds
        or candidate.operator_minutes > baseline.operator_minutes
        or baseline.latency_p95_seconds - candidate.latency_p95_seconds < latency_gain
    ):
        return "STAY_IMPROVEMENT_UNVERIFIED"
    if not (fallback_verified and full_cost_reviewed and owner_approved):
        return "STAY_REVIEW_INCOMPLETE"
    return "ELIGIBLE_FOR_MIGRATION_REVIEW"


def run(fixture: dict) -> dict:
    if fixture["schema_version"] != "1":
        raise ValueError("unsupported provider-scenario version")
    rates = {name: VideoRates(**rates) for name, rates in fixture["video_rates_usd"].items()}
    fallback = fixture["fallback"]
    rows = {}
    for name, inputs in fixture["workloads"].items():
        volumes = Workload(**inputs).volumes()
        rows[name] = {
            "volumes": volumes,
            "primary_video_costs": {
                provider: rate.subtotal(
                    source=volumes["primary_source_minutes"],
                    viewers=volumes["primary_viewer_minutes"],
                    storage=volumes["primary_retained_minutes"],
                )
                for provider, rate in rates.items()
            },
            "fallback": {
                "route": fallback,
                "video_costs": rates[fallback].subtotal(
                    source=volumes["fallback_source_minutes"],
                    viewers=volumes["fallback_viewer_minutes"],
                    storage=volumes["fallback_retained_minutes"],
                ),
            },
        }
    review = fixture["synthetic_route_review"]
    return {
        "schema_version": "1",
        "source_date": fixture["source_date"],
        "currency": "USD",
        "rate_evidence": fixture["rate_evidence"],
        "excluded_costs": fixture["unpriced_cost_dimensions"],
        "workloads": rows,
        "synthetic_decision": review_route(
            RouteMetrics(**review["baseline"]), RouteMetrics(**review["candidate"]), **review["gate"]
        ),
    }


if __name__ == "__main__":
    print(json.dumps(run(json.loads(FIXTURE.read_bytes())), indent=2, default=str))
