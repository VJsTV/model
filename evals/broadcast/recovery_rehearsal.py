"""Replay a synthetic three-channel recovery timeline with exact receipt fencing."""

from datetime import timedelta
import json
from pathlib import Path

from vjstv.broadcast import ApplyReceipt, PlaybackReport
from vjstv.contracts import require_version

FIXTURE = Path(__file__).with_name("recovery-scenarios.v1.json")


def run(controller, start, peer, fixture=None):
    if fixture is None:
        fixture = json.loads(FIXTURE.read_bytes())
    require_version(fixture["schema_version"])
    operations, timeline = {}, []
    for step in fixture["steps"]:
        now = start + timedelta(seconds=step["at_seconds"])
        name = step["channel"]
        action = step["action"]
        if action == "tick":
            tick = controller.tick(name, now)
            if "save_as" in step:
                if tick.operation is None:
                    raise AssertionError("fixture expected a revision-bound operation")
                operations[step["save_as"]] = tick.operation
            observed = tick.decision
            asset = tick.operation.asset_id if tick.operation else None
        else:
            operation = operations[step["operation"]]
            if operation.channel != name:
                raise AssertionError("fixture assigned an operation to the wrong channel")
            asset = operation.asset_id
            if action == "ack":
                observed = controller.acknowledge(
                    ApplyReceipt(operation, "host", True, now), peer("host", now), now
                ).value
            elif action == "observe":
                report = PlaybackReport(
                    operation,
                    "probe",
                    now - timedelta(seconds=1),
                    now,
                    0,
                    step["frames_after"],
                    True,
                )
                accepted = controller.observe(report, peer("probe", now), now)
                observed = (
                    controller.status(name, now).observation.value if accepted else "REJECTED"
                )
            else:
                raise AssertionError("unknown fixture action")
        if observed != step["expect"]:
            raise AssertionError(
                f"{name} at {step['at_seconds']} expected {step['expect']}, got {observed}"
            )
        timeline.append(
            {
                "at_seconds": step["at_seconds"],
                "channel": name,
                "action": action,
                "decision": observed,
                "asset": asset,
                "observations": {
                    channel: controller.status(channel, now).observation.value
                    for channel in fixture["channels"]
                },
            }
        )
    incidents = [
        {
            "channel": row.channel,
            "revision": row.revision,
            "code": row.code,
            "owner": row.owner,
            "detected_at": row.detected_at.isoformat(),
            "restored_at": row.restored_at.isoformat() if row.restored_at else None,
            "seconds_to_restore": row.seconds_to_restore,
        }
        for channel in fixture["channels"]
        for row in controller.incidents(channel)
    ]
    expected = fixture["expected_recovery"]
    if not incidents or any(
        item["channel"] != expected["channel"]
        or item["seconds_to_restore"] != expected["seconds_from_detection"]
        for item in incidents
    ):
        raise AssertionError("fixture recovery differs from reviewed outcome")
    return {
        "schema_version": "1",
        "rehearsal": fixture["rehearsal"],
        "timeline": timeline,
        "incidents": incidents,
    }


if __name__ == "__main__":
    from test_broadcast_recovery import RecoveryTests, NOW
    from vjstv.broadcast_recovery import RecoveryPolicy

    fixture = RecoveryTests()
    fixture.setUp()
    try:
        report = run(fixture.control(policy=RecoveryPolicy(primary_attempts=1)), NOW, fixture.peer)
        print(json.dumps(report, indent=2))
    finally:
        fixture.doCleanups()
