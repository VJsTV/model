"""Synthetic three-channel programming versus a fixed human baseline."""
import json

from test_editorial_programming import Fixture, SCOPE, proof


def run():
    fixture = Fixture(from_fixture=True)
    exclusions = ("premiere",)
    result = fixture.programmer.plan(SCOPE, fixture.request, withdrawn=exclusions)
    manual = fixture.programmer.plan(SCOPE, fixture.request, manual=fixture.data["manual"], withdrawn=exclusions)
    recovery = fixture.programmer.replacement(
        SCOPE, fixture.request, fixture.data["manual"], "channel-1-block-2",
        proof("synthetic-premiere-cancellation"), withdrawn=exclusions,
    )
    variant = {**fixture.data, "sponsor_spend": {"campaign": 10000000}}
    from test_editorial_programming import fixture_request
    fixture.candidates, same_request, _ = fixture_request(variant)
    assert fixture.programmer.plan(SCOPE, same_request, withdrawn=exclusions) == result
    return {"schema_version": "1", "suite": "synthetic_three_channel_programming",
            "manual": manual["metrics"], "editorial": result["metrics"], "replacement": recovery,
            "sponsor_spend_invariant": True, "manual_draft": manual, "editorial_draft": result}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
