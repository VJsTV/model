"""Verify the shipped schemas against the same vectors as the Python contracts."""
from datetime import date
from importlib.resources import files
import json
from pathlib import Path
import subprocess
import sys
import unittest

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from contract_cases import cases
from vjstv.catalog import Access, Catalog
from vjstv.catalog.contracts import Snapshot
from vjstv.catalog.search import Query, discover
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

        media_fixture = Path(__file__).parent / "fixtures/offline-media/analysis-artifacts.v1.json"
        for name, result in json.loads(media_fixture.read_bytes()).items():
            Draft202012Validator(schemas[name], registry=registry).validate(result)

        fixture = files("vjstv").joinpath("fixtures", "synthetic_status.json")
        evidence = json.loads(fixture.read_text(encoding="utf-8"))["evidence"]
        Draft202012Validator(schemas["evidence-ref"], registry=registry).validate(evidence)
        for trace in json.loads(json.dumps(demo(include_trace=True)))["traces"]:
            Draft202012Validator(schemas["trace"], registry=registry).validate(trace)

        domain_card = json.loads(subprocess.check_output(
            [sys.executable, "-m", "evals.qualification.domain_suite", "--measure"],
            cwd=Path(__file__).resolve().parents[1],
        ))
        Draft202012Validator(schemas["domain-qualification-scorecard"], registry=registry).validate(domain_card)

        fixtures = Path(__file__).parent / "fixtures"
        identity = json.loads((fixtures / "creative-identities.v1.json").read_bytes())
        production = json.loads((fixtures / "creative-production.v1.json").read_bytes())
        catalogue = json.loads((fixtures / "audiovisual-graph.v1.json").read_bytes())
        for kind, body in (("creative-identities", identity), ("production-credits", production)):
            Draft202012Validator(schemas[kind], registry=registry).validate(body)

        graph_validator = Draft202012Validator(schemas["audiovisual-graph"], registry=registry)
        graph_validator.validate(catalogue)
        graph_validator.validate(Snapshot.parse(catalogue).to_wire())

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

        graph = Catalog()
        self.addCleanup(graph.close)
        graph.replace(Snapshot.parse(catalogue), expected_generation=0, store_allowed=lambda _: True)
        access = Access(lambda _: True, lambda _: True, lambda _: True, lambda _: True, lambda _: True)
        search = discover(graph, Query("fulldome projection"), access, as_of=date(2026, 1, 1), creative=view)
        Draft202012Validator(schemas["audiovisual-search-result"], registry=registry).validate(search.to_wire())


if __name__ == "__main__":
    unittest.main(verbosity=2)
