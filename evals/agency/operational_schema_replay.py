"""Verify the shipped coordinator, editorial and recipient report contracts."""

from importlib.resources import files
import json

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from examples.agency.pilot import VARIANTS, run
from vjstv.agency.agent_contracts import Request


def main():
    schemas = {
        path.name: json.loads(path.read_text())
        for path in files("vjstv").joinpath("schemas", "v1").iterdir()
        if path.name.endswith(".schema.json")
    }
    registry = Registry().with_resources((schema["$id"], Resource.from_contents(schema)) for schema in schemas.values())

    def validate(filename, record):
        validator = Draft202012Validator(schemas[filename], registry=registry,
                                         format_checker=Draft202012Validator.FORMAT_CHECKER)
        error = next(validator.iter_errors(record), None)
        if error is not None:
            raise AssertionError(f"{filename} at {list(error.absolute_path)}: {error.message[:180]}")

    reports = [run(variant) for variant in VARIANTS]
    validate("offline-agency-pilot.schema.json", reports)
    for report in reports:
        for card in report.get("agent_views", {}).values():
            validate("local-agent.schema.json", card)
            draft = card.get("draft") or {}
            if "handoff" in draft:
                request = {
                    "schema_version": "1", "task_id": draft["task_id"], "trace_id": draft["trace_id"],
                    "scope": draft["scope"], "instruction": "staff brief", "mode": "reviewed_rules",
                    "budget": {"calls": 8, "model_tokens": 0, "wall_ms": 20000, "step_ms": 3000},
                    "handoff": draft["handoff"],
                }
                validate("local-agent.schema.json", request)
                assert Request.parse(request).handoff.proposal_digest == draft["handoff"]["proposal_digest"]
        programming = report.get("role_views", {}).get("broadcasting_intelligence")
        if programming:
            validate("editorial-programming.schema.json", programming["draft"])
            if programming["replacement_review"]:
                validate("editorial-programming.schema.json", programming["replacement_review"])
    print(json.dumps({"verified_variants": len(VARIANTS), "contracts": ["pilot", "agent", "editorial"]}))


if __name__ == "__main__":
    main()
