"""Classify known offline failures with independent synthetic player evidence."""

from datetime import datetime, timedelta
import json
from pathlib import Path

from vjstv.broadcast import ApplyReceipt, Operation, PlaybackReport
from vjstv.broadcast_qos import Health, Interval, Layer, Probe, Programme, Receipt, Signal, Target, evaluate
from vjstv.contracts import require_version

FIXTURE = Path(__file__).with_name("diagnosis-rehearsal.v1.json")


def run(fixture):
    require_version(fixture["schema_version"])
    start = datetime.fromisoformat(fixture["clock"])

    def at(seconds):
        return start + timedelta(seconds=seconds)

    result = []
    for case in fixture["cases"]:
        operation = Operation(case["id"], "ch2", "revision-fixture", 1, "slot-fixture",
                              "asset-fixture", start, at(2))
        applied = ApplyReceipt(operation, "fixture-host", True, at(1))
        target = Target(operation, "fixture-route", "fixture-host", Interval(start, at(10)),
                        Programme.LIVE, application=applied)
        playback = PlaybackReport(operation, "independent-probe", at(3), at(4), 5, 5,
                                  case.get("frozen", False))
        recovery = PlaybackReport(operation, "independent-probe", at(6), at(8), 5, 11, True)
        evidence = [
            Probe(Receipt("player-failure", operation, target.route, playback.observer_id, at(4)), playback),
            Probe(Receipt("player-recovery", operation, target.route, recovery.observer_id, at(8)), recovery),
        ]
        for name, state in case["signals"].items():
            evidence.append(Signal(Receipt(name, operation, target.route, f"fixture-{name}", at(3)),
                                   Layer(name), at(3), Health(state), "fixture-component"))
        [channel] = evaluate((target,), evidence, as_of=at(10), admit=lambda *_: True)["channels"]
        [incident] = channel["incidents"]
        result.append({"id": case["id"], "expected": case["expected"], "diagnosis": incident["code"],
                       "matched": case["expected"] == incident["code"],
                       "seconds_to_detect": incident["seconds_to_detect"],
                       "seconds_to_restore": incident["seconds_to_restore"],
                       "opening_evidence_ids": incident["opening_evidence_ids"],
                       "restoration_evidence_ids": incident["restoration_evidence_ids"]})
    return {"schema_version": "1", "measurement": "synthetic_rehearsal", "cases": result,
            "matched": sum(case["matched"] for case in result)}


if __name__ == "__main__":
    print(json.dumps(run(json.loads(FIXTURE.read_bytes())), indent=2))
