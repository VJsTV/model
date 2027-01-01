"""Verify the shipped schemas against the same vectors as the Python contracts."""
from datetime import date
from importlib.resources import files
import json
from pathlib import Path
from runpy import run_path
import unittest

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from contract_cases import cases
from vjstv.agency.opportunities import DiscoveryQuery
from vjstv.cli import demo
from vjstv.identity import IdentityAccess, IdentityIndex
from vjstv.identity.contracts import IdentitySnapshot
from vjstv.identity.review import ReviewJournal
from vjstv.studios import ProductionAccess, ProductionIndex


class SchemaTests(unittest.TestCase):
    def test_wire_fixtures(self):
        schemas = {}
        registry = Registry()
        for path in files("vjstv").joinpath("schemas", "v1").iterdir():
            if path.name.endswith(".schema.json"):
                schema = json.loads(path.read_text(encoding="utf-8"))
                Draft202012Validator.check_schema(schema)
                registry = registry.with_resource(schema["$id"], Resource.from_contents(schema))
                schemas[path.name.removesuffix(".schema.json")] = schema

        for kind, body, accepted in cases():
            with self.subTest(kind=kind, body=body):
                validator = Draft202012Validator(schemas[kind], registry=registry)
                self.assertEqual(validator.is_valid(body), accepted)

        fixture = files("vjstv").joinpath("fixtures", "synthetic_status.json")
        evidence = json.loads(fixture.read_text(encoding="utf-8"))["evidence"]
        Draft202012Validator(schemas["evidence-ref"], registry=registry).validate(evidence)
        for trace in json.loads(json.dumps(demo(include_trace=True)))["traces"]:
            Draft202012Validator(schemas["trace"], registry=registry).validate(trace)

        fixtures = Path(__file__).parent / "fixtures"
        identity = json.loads((fixtures / "creative-identities.v1.json").read_bytes())
        production = json.loads((fixtures / "creative-production.v1.json").read_bytes())
        for kind, body in (("creative-identities", identity), ("production-credits", production)):
            Draft202012Validator(schemas[kind], registry=registry).validate(body)

        snapshot = IdentitySnapshot.parse(identity)
        journal = ReviewJournal(":memory:", snapshot, review_verified=lambda _: False,
                                evidence_allowed=lambda _: True)
        self.addCleanup(journal.close)
        identities = IdentityIndex(snapshot, journal).view(
            IdentityAccess(lambda _: True, lambda _: True), as_of=date(2026, 1, 1)
        )
        allows = ProductionAccess(lambda _: True, lambda _: True, lambda _: True, lambda _: True)
        view = ProductionIndex.parse(snapshot, production).view(identities, allows)
        profile = view.public_profile("artist-aurora-a")
        Draft202012Validator(schemas["creative-public-profile"], registry=registry).validate(profile.to_wire())

        agency_evals = Path(__file__).resolve().parents[1] / "evals/agency"
        replay = run_path(str(agency_evals / "opportunity_replay.py"))
        notices = json.loads(replay["FIXTURE"].read_bytes())
        _, _, _, feeds = replay["load"](notices)
        for pages in feeds.values():
            for page in pages:
                for notice in page:
                    Draft202012Validator(schemas["agency-opportunity-notice"], registry=registry).validate(
                        notice.to_wire()
                    )
        watchlist = replay["replay"](notices, query=DiscoveryQuery(venue_countries=frozenset({"FR"})))["watchlist"]
        Draft202012Validator(schemas["agency-opportunity-watchlist"], registry=registry).validate(watchlist)
        report = run_path(str(agency_evals / "project_workflow_replay.py"))["run"]()
        for key in ("manager_checklist", "client_draft", "private_compensation_estimate", "private_partial_settlement"):
            Draft202012Validator(schemas["agency-project-report"], registry=registry).validate(report[key])


if __name__ == "__main__":
    unittest.main(verbosity=2)
