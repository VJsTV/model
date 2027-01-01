"""Validate the installed sponsor contract against real serialized witnesses and reports."""
from importlib.resources import files
import json

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from evals.broadcast.sponsor_delivery_replay import run as report_replay
from test_sponsor_delivery import AS_OF, CREATIVE, DRAFT, Fixture, applied, interval, obligation, playback, render, witness
from vjstv.partnerships.delivery import (
    Apply, Medium, Reach, SiteCoverage, observation_from_wire, observation_to_wire,
)


def run():
    schemas = {
        file.name: json.loads(file.read_text())
        for file in files("vjstv").joinpath("schemas", "v1").iterdir()
        if file.name.endswith(".schema.json")
    }
    registry = Registry().with_resources((value["$id"], Resource.from_contents(value)) for value in schemas.values())
    validator = Draft202012Validator(schemas["sponsor-delivery.schema.json"], registry=registry,
                                    format_checker=Draft202012Validator.FORMAT_CHECKER)
    channel = obligation()
    website = obligation(Medium.WEBSITE, 2)
    broadcast = applied(channel)
    assert Apply.parse(broadcast.to_wire()) == broadcast
    observations = (
        playback(channel, "playback", 0, 20),
        render(website, "website", 10, viewable=True),
        SiteCoverage(witness(website, "coverage", 30), interval(0, 30), ("website",)),
        Reach(witness(website, "audience", 30, public=True), interval(0, 30), CREATIVE, 12, "audited"),
    )
    documents = [channel.to_wire(), website.to_wire(), broadcast.to_wire()]
    for row in observations:
        record = observation_to_wire(row)
        assert observation_from_wire(record) == row
        documents.append(record)
    replay = report_replay()
    documents.extend((replay["sponsor_report"], replay["reviewed_credit_proposal"]))
    summary = Fixture().engine.sponsor_report(
        DRAFT, 1, "fixture-sponsor", (channel, website), (broadcast, applied(website)), observations,
        as_of=AS_OF, authorize_recipient=lambda _, __, recipient: recipient == "fixture-sponsor",
    )
    documents.append(summary)
    for record in documents:
        validator.validate(record)
    broken = {**replay["sponsor_report"], "unique_reach_total": 1}
    if validator.is_valid(broken):
        raise AssertionError("an unsupported cross-outlet reach total passed schema validation")
    return {"validated_records": len(documents), "unqualified_reach_total_rejected": True}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
