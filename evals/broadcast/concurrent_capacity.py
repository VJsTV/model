"""Compare offline concurrent broadcast capacity, common failures and cost assumptions."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import re
import shutil
import subprocess
from time import monotonic

from .provider_scenarios import FIXTURE as RATE_FIXTURE
from .provider_scenarios import VideoRates, Workload, amount

FIXTURE = Path(__file__).with_name("concurrent-capacity.v1.json")


@dataclass(frozen=True)
class Route:
    channels: int
    ingest_mbps: Decimal
    delivery_mbps: Decimal
    latency_p95_seconds: Decimal
    failure_domains: tuple[str, ...]
    allowed: bool

    def __post_init__(self):
        if (type(self.channels) is not int or not 1 <= self.channels <= 128 or type(self.allowed) is not bool
                or not self.failure_domains or any(not isinstance(item, str) or not item.isidentifier()
                                                   for item in self.failure_domains)):
            raise ValueError("invalid scenario route")
        for field in ("ingest_mbps", "delivery_mbps", "latency_p95_seconds"):
            object.__setattr__(self, field, amount(getattr(self, field)))

    def capacity(self, feed_mbps, delivery_per_channel):
        if not self.allowed:
            return 0
        delivery = int(self.delivery_mbps / delivery_per_channel) if delivery_per_channel else self.channels
        return min(self.channels, int(self.ingest_mbps / feed_mbps), delivery)


def simulate(workload, primary, standby, *, feed_mbps, failure_domain, outage_seconds, switch_seconds):
    feed = amount(feed_mbps)
    duration = workload.source_minutes_per_channel * 60
    if (feed <= 0 or not failure_domain.isidentifier()
            or type(outage_seconds) is not int or not 0 <= outage_seconds <= duration
            or type(switch_seconds) is not int or switch_seconds < 0):
        raise ValueError("invalid outage scenario")
    viewers = workload.viewers_per_channel
    egress = workload.delivered_mbps * viewers
    primary_slots = min(workload.channels, primary.capacity(feed, egress))
    standby_slots = min(workload.channels, standby.capacity(feed, egress))
    primary_lost = failure_domain in primary.failure_domains
    standby_lost = failure_domain in standby.failure_domains
    primary_seconds = primary_slots * (duration - outage_seconds if primary_lost else duration)
    active_standby = standby_slots if primary_lost and not standby_lost else 0
    standby_seconds = active_standby * max(outage_seconds - switch_seconds, 0)
    eligible = workload.channels * duration
    return {
        "eligible_channel_seconds": eligible,
        "modeled_unserved_channel_seconds": eligible - primary_seconds - standby_seconds,
        "modeled_served_fraction": Decimal(primary_seconds + standby_seconds) / eligible,
        "primary_steady_capacity": primary_slots,
        "standby_steady_capacity": standby_slots,
        "simultaneous_channels_on_standby": active_standby if standby_seconds else 0,
        "modeled_first_fallback_seconds": switch_seconds if standby_seconds else None,
        "common_failure": primary_lost and standby_lost,
        "primary_viewer_minutes": Decimal(primary_seconds * viewers) / 60,
        "standby_viewer_minutes": Decimal(standby_seconds * viewers) / 60,
        "required_ingest_mbps": feed * workload.channels,
        "required_delivery_mbps": egress * workload.channels,
        "primary_latency_p95_assumption_seconds": primary.latency_p95_seconds,
        "standby_latency_p95_assumption_seconds": standby.latency_p95_seconds,
    }


def _self_hosted_cost(volumes, workload, quote):
    # Hypothetical full-horizon reserved host and transfer. An absent quote remains unknown.
    quantities = {
        "host_hourly_usd": Decimal(workload.source_minutes_per_channel) / 60,
        "delivery_gb_usd": volumes["primary_viewer_minutes"] * workload.delivered_mbps * Decimal("0.0075"),
        "operator_monthly_usd": Decimal(1),
    }
    lines = {field: amount(quote[field]) * quantity if quote[field] is not None
             else None if quantity else Decimal(0) for field, quantity in quantities.items()}
    unknown = [field for field, value in lines.items() if value is None]
    return {"scenario_lines_usd": lines, "unpriced": unknown,
            "scenario_subtotal_usd": (sum(lines.values(), start=Decimal(0)) if not unknown else None)}


def run(fixture, rates):
    if fixture["schema_version"] != "1":
        raise ValueError("unknown concurrent broadcast scenario version")
    workload = Workload(**rates["workloads"][fixture["workload"]])
    rows = []
    for plan in fixture["plans"]:
        primary, standby = Route(**plan["primary"]), Route(**plan["standby"])
        volumes = simulate(workload, primary, standby, feed_mbps=fixture["feed_mbps"], **plan["outage"])
        provider = plan["provider"]
        if provider == "isolated-ffmpeg-cdn":
            primary_pricing = _self_hosted_cost(volumes, workload, plan["self_hosted_quote"])
        else:
            primary_pricing = VideoRates(**rates["video_rates_usd"][provider]).subtotal(
                source=workload.volumes()["primary_source_minutes"],
                viewers=volumes["primary_viewer_minutes"], storage=workload.primary_retained_minutes,
            )
        rows.append({"id": plan["id"], "provider": provider, **volumes,
                     "primary_pricing": primary_pricing, "standby_cost_usd": None})
    return {"schema_version": "1", "basis": "explicit_offline_scenarios", "source_date": rates["source_date"],
            "unpriced_dimensions": rates["unpriced_cost_dimensions"], "plans": rows}


def encoder_benchmark():
    """Measure one and three local encodes of generated frames with a null output."""
    from ..capacity.benchmark import _ffmpeg

    executable = shutil.which("ffmpeg")
    if executable is None:
        return {"state": "not_executed"}
    args = ["-cpucount", "1", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
            "-frames:v", "150", "-an", "-c:v", "libx264", "-threads", "1",
            "-preset", "ultrafast", "-progress", "pipe:2", "-f", "null", "-"]
    rows = []
    for count in (1, 3):
        start = monotonic()
        try:
            with ThreadPoolExecutor(max_workers=count) as pool:
                observations = list(pool.map(lambda _: _ffmpeg(executable, args), range(count)))
        except (OSError, subprocess.SubprocessError):
            return {"state": "not_executed"}
        if any(not re.search(r"^frame=150\s*$", row.stderr, re.MULTILINE) for row in observations):
            return {"state": "incomplete_generated_workload"}
        elapsed = monotonic() - start
        peak = [int(value) * 1024 for row in observations for value in re.findall(r"bench: maxrss=(\d+)KiB", row.stderr)]
        rows.append({"parallel_encoders": count, "frames": count * 150, "elapsed_seconds": elapsed,
                     "aggregate_frames_per_second": count * 150 / elapsed,
                     "max_reported_encoder_rss_bytes": max(peak, default=None)})
    return {"state": "measured_local_generated_frames", "rows": rows}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--encoders", action="store_true", help="measure local CPU encoding of generated frames")
    args = parser.parse_args()
    report = run(json.loads(FIXTURE.read_bytes()), json.loads(RATE_FIXTURE.read_bytes()))
    report["encoder_throughput"] = encoder_benchmark() if args.encoders else {"state": "not_executed"}
    print(json.dumps(report, indent=2, default=str, allow_nan=False))


if __name__ == "__main__":
    main()
