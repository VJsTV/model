"""Verify the shipped schemas against the same vectors as the Python contracts."""
from datetime import date
from importlib.resources import files
import json
from pathlib import Path
from runpy import run_path
import subprocess
import sys
import unittest

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from contract_cases import cases
from vjstv.agency.opportunities import DiscoveryQuery
from vjstv.catalog import Access, Catalog
from vjstv.catalog.contracts import Snapshot
from vjstv.catalog.search import Query, discover
from vjstv.cli import demo
from vjstv.inference.broker import validate_metrics
from vjstv.inference.wire import Request, validate_result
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

        playlist = Path(__file__).with_name("fixtures") / "broadcast-playlist-wire.v1.json"
        Draft202012Validator(schemas["broadcast-playlist"], registry=registry).validate(
            json.loads(playlist.read_bytes())
        )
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


    def test_local_inference_wire_retrieval_and_metrics(self):
        path = Path(__file__).resolve().parents[1] / "docs/architecture/inference-wire.v2.schema.json"
        schema = json.loads(path.read_bytes())
        Draft202012Validator.check_schema(schema)
        check = Draft202012Validator(schema)
        request = {"schema_version": "2", "op": "infer", "classification": "PUBLIC", "trace_id": "test",
                   "model_digest": "sha256:" + "0" * 64, "capability": "rerank", "purpose": "portfolio_eval",
                   "prompt": '{"query":"geometric","document":"shape"}', "output_tokens": 1, "timeout_ms": 1000,
                   "media": None, "output_schema": None, "functions": {}}
        check.validate(request)
        parsed = Request.parse(request)
        reply = {"schema_version": "2", "status": "completed", "model_digest": request["model_digest"],
                 "trace_id": request["trace_id"], "output": validate_result(parsed, 1.25),
                 "metrics": {"input_tokens": 2, "output_tokens": 0, "load_ms": 10, "first_token_ms": None,
                             "peak_worker_rss_bytes": 1000, "peak_device_bytes": None,
                             "peak_process_tree_rss_bytes": None}}
        check.validate(reply)
        validate_metrics(reply["metrics"], 1)
        reply["metrics"]["decode_tokens_per_second"] = None
        check.validate(reply)
        validate_metrics(reply["metrics"], 1)
        check.validate({"schema_version": "2", "status": "model_load_failed"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
