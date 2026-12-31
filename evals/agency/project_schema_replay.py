"""Validate the journal replay and generated private and client project reports."""
from importlib.resources import files
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from test_agency_project_proposals import FIXTURE, ProposalTests
from test_agency_projects import NOW, SCOPE
from vjstv.agency.project_proposals import Proposal, manager_checklist
from vjstv.agency.projects import Step


def run():
    schemas = {
        file.name.removesuffix(".schema.json"): json.loads(file.read_text())
        for file in files("vjstv").joinpath("schemas", "v1").iterdir()
        if file.name.endswith(".schema.json")
    }
    registry = Registry().with_resources((value["$id"], Resource.from_contents(value)) for value in schemas.values())

    def validator(name):
        return Draft202012Validator(schemas[name], registry=registry,
                                    format_checker=Draft202012Validator.FORMAT_CHECKER)

    event_path = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "agency" / "project-journal.v1.json"
    events = json.loads(event_path.read_text())["events"]
    event_validator = validator("agency-project-event")
    for event in events:
        event_validator.validate(event)
    raw = json.loads(FIXTURE.read_text())
    validator("agency-project-proposal").validate(raw)
    proposal = Proposal.parse(raw)
    fixture = ProposalTests()
    fixture.setUp()
    try:
        fixture.draft(proposal)
        fixture.f.review(proposal.digest)
        service = fixture.service
        manager = service.internal_estimate(SCOPE, "manager")
        client = service.client_draft(SCOPE, "client")
        fixture.start(proposal)
        checklist = manager_checklist(fixture.f.journal, SCOPE, "manager")
        fixture.f.event(Step.DELIVER, "artist-a", target="rehearsal")
        fixture.f.event(Step.ACCEPT, "client", target="rehearsal")
        fixture.f.event(Step.CANCEL, target="synthetic-cancel")
        settlement = service.settlement(SCOPE, "manager", NOW.date())
    finally:
        fixture.doCleanups()
    report_validator = validator("agency-project-report")
    for output in (manager, client, checklist, settlement):
        report_validator.validate(output)
    if report_validator.is_valid({**client, "private_compensation": manager["artists"]}):
        raise AssertionError("client schema accepted an internal field")
    return {"event_receipts": len(events), "proposal_inputs": 1, "reports": 4, "private_field_rejected": True}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
