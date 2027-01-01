"""Validate the shipped inventory and proposal schemas against actual wire outputs."""
from dataclasses import replace
from importlib.resources import files
import json

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from evals.agency.sponsorship_integration import plan
from test_sponsor_inventory import BUYER, Fixture, catalogue
from test_sponsor_packages import FIXTURE
from test_brand_prospects import brief
from vjstv.partnerships.brands import Format
from vjstv.partnerships.packages import Packages, Rate, Request


def run():
    schemas = {
        file.name: json.loads(file.read_text())
        for file in files("vjstv").joinpath("schemas", "v1").iterdir()
        if file.name.endswith(".schema.json")
    }
    registry = Registry().with_resources((schema["$id"], Resource.from_contents(schema)) for schema in schemas.values())

    def validator(name):
        return Draft202012Validator(schemas[name], registry=registry,
                                    format_checker=Draft202012Validator.FORMAT_CHECKER)

    data = json.loads(FIXTURE.read_text())
    fixture = Fixture()
    fixture.load()
    try:
        validator("advertising-plan.schema.json").validate(plan())
        validator("brand-prospect.schema.json").validate(
            replace(brief(), additional_formats=(Format.PROMOTED_EVENT,)).to_wire()
        )
        rates = tuple(Rate.parse(row) for row in data["rates"])
        service = Packages(
            fixture.inventory, rate_source=lambda *_: rates, authorize=lambda *_: True, evidence_current=lambda *_: True,
            campaign_current=lambda *_: True, verify_proposal=lambda *_: True, clock=lambda: fixture.now,
        )
        compared = service.compare(BUYER, Request.parse(data["request"]))
        packages = validator("sponsorship-package.schema.json")
        for record in (data, *data["rates"], data["request"], compared.to_wire(),
                       *(row.to_wire() for row in compared.options)):
            packages.validate(record)
        choice = compared.options[-1]
        draft = service.client_draft(BUYER, choice)
        packages.validate(draft)
        if packages.is_valid({**draft, "private_margin": 100}):
            raise AssertionError("client schema accepted an internal cost")
        inventory = validator("sponsor-inventory.schema.json")
        stock = catalogue()
        inventory.validate(stock.to_wire())
        inventory.validate(replace(stock, policies=(
            stock.policies[0], replace(stock.policies[1], excluded_categories=("alcohol",))
        )).to_wire())
        inventory.validate(fixture.hold("schema-draft", choice.claims))
        return {"inventory_records": 3, "package_records": 11, "multi_format_brief_checked": True,
                "private_field_rejected": True, "manager_plan_checked": True}
    finally:
        fixture.inventory.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
