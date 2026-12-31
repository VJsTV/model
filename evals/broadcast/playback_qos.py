"""Reproduce the three-channel playback QoS benchmark without any media or network."""

from datetime import datetime, timedelta
import json
from pathlib import Path

from vjstv.broadcast import Operation, PlaybackReport
from vjstv.broadcast_qos import (
    Health, Interval, Layer, Probe, Programme, Receipt, Recording, Signal, Startup, Target, evaluate,
)
from vjstv.contracts import require_version

FIXTURE = Path(__file__).with_name("playback-qos.v1.json")


def load(fixture):
    require_version(fixture["schema_version"])
    clock = datetime.fromisoformat(fixture["clock"])

    def at(seconds):
        return clock + timedelta(seconds=seconds)

    targets = {}
    for item in fixture["targets"]:
        name = item["name"]
        interval = Interval(at(item["from"]), at(item["until"]))
        operation = Operation(
            name, item["channel"], item["revision"], 1,
            f"slot-{name}", f"asset-{name}", interval.start, interval.end,
        )
        targets[name] = Target(
            operation, item["route"], "host", interval, Programme(item["programme"]),
            item.get("record", False), item.get("audio", False),
        )

    def receipt(item, reporter, observed):
        target = targets[item["name"]]
        return Receipt(
            item["id"], target.operation, item.get("route", target.route), reporter,
            at(item.get("received", observed)),
        )

    rows = []
    for item in fixture["probes"]:
        received = receipt(item, item.get("reporter", "viewer-probe"), item["until"])
        buffering = item.get("buffering", False)
        report = PlaybackReport(
            received.operation, received.reporter_id, at(item["from"]), at(item["until"]),
            *item["frames"], item.get("playable", not buffering),
        )
        raw_startup = item.get("startup")
        startup = None
        if raw_startup:
            attempt, request, first = raw_startup
            startup = Startup(attempt, at(request), at(first) if first is not None else None)
        rows.append(Probe(received, report, buffering, item.get("audible"), startup))
    for item in fixture["signals"]:
        layer = Layer(item["layer"])
        rows.append(Signal(
            receipt(item, f"telemetry-{layer.value}", item["at"]), layer, at(item["at"]),
            Health(item["health"]), item["reason"], item.get("bitrate_bps"), item.get("dropped_frames"),
        ))
    for item in fixture["recordings"]:
        rows.append(Recording(
            receipt(item, "recording-audit", item["until"]),
            Interval(at(item["from"]), at(item["until"])), item["continuous"],
        ))
    return tuple(targets.values()), tuple(rows), at(fixture["as_of_seconds"])


def admit_fixture(target, receipt, layer, as_of):
    expected = {
        Layer.PLAYBACK: "viewer-probe",
        Layer.RECORDING: "recording-audit",
    }.get(layer, f"telemetry-{layer.value}")
    return receipt.reporter_id == expected


def run(fixture):
    targets, rows, as_of = load(fixture)
    report = evaluate(targets, rows, as_of=as_of, admit=admit_fixture)
    results = {
        item["channel"]: [
            item["eligible_seconds"], item["verified_playable_seconds"],
            item["verified_unavailable_seconds"], item["unknown_seconds"],
        ]
        for item in report["channels"]
    }
    if results != fixture["expected"]:
        raise AssertionError(f"QoS benchmark diverged from fixture oracle: {results}")
    return report


if __name__ == "__main__":
    print(json.dumps(run(json.loads(FIXTURE.read_bytes())), indent=2))
