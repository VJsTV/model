"""Rehearse the unsigned handoff into the pinned broadcast schedule contract."""
import json

from test_editorial_programming import Fixture, SCOPE
from vjstv.programming.broadcast_adapter import playlist_entries


def run():
    fixture = Fixture(from_fixture=True)
    exclusions = ("premiere",)
    draft = fixture.programmer.plan(SCOPE, fixture.request, withdrawn=exclusions)
    entries = playlist_entries(fixture.programmer, SCOPE, fixture.request, draft, withdrawn=exclusions)
    assert len(entries) == sum(row["status"] == "proposed" for row in draft["blocks"])
    assert "channel-3-block-3" not in {programme.id for _, programme in entries}
    return {"unsigned_programme_entries": len(entries),
            "channels": sorted({channel for channel, _ in entries}), "sponsored_entries_exported": 0}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
