"""Verify the shipped schemas against the same vectors as the Python contracts."""
from importlib.resources import files
import json
import unittest

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from contract_cases import cases
from vjstv.cli import demo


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
