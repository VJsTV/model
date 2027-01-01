"""Check the installed partnership schemas against real serialized outputs."""
import json
from importlib.resources import files

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from evals.agency.brand_clearance_replay import FIXTURES
from test_brand_clearance import Fixture
from test_brand_prospects import FIT, SCOPE, proof
from vjstv.partnerships.brands import Catalogue, Programme
from vjstv.partnerships.clearance import DraftRegister, LinkedDraft, LinkedKind


def run():
    schemas = {file.name: json.loads(file.read_text())
               for file in files("vjstv").joinpath("schemas", "v1").iterdir()
               if file.name.endswith(".schema.json")}
    registry = Registry().with_resources((schema["$id"], Resource.from_contents(schema)) for schema in schemas.values())

    def validator(name):
        return Draft202012Validator(schemas[name], registry=registry,
                                    format_checker=Draft202012Validator.FORMAT_CHECKER)

    f = Fixture()
    raw = json.loads((FIXTURES / "prospects.v1.json").read_text())["catalogue"]
    f.advertiser.catalogue = Catalogue.parse(raw)
    prospects = validator("brand-prospect.schema.json")
    for record in (raw, f.request.to_wire(), f.advertiser.prospects.rank(SCOPE, FIT),
                   f.advertiser.prospects.prioritize_organizations(SCOPE, FIT),
                   f.advertiser.prospects.programming(SCOPE, "campaign", 1, (
        Programme("synthetic-performance", "fixture-r1", FIT, (proof("programme"),)),
    ))):
        prospects.validate(record)
    clearance = validator("brand-clearance.schema.json")
    receipt = f.evaluate()
    drafts = DraftRegister(f.engine)
    draft = drafts.link(SCOPE, "offer", LinkedKind.PROPOSAL, f.creative)
    linked = LinkedDraft("offer", LinkedKind.PROPOSAL, f.creative, receipt)
    for record in (f.creative.to_wire(), f.review_state.to_wire(), receipt.to_wire(), linked.to_wire(), draft,
                   drafts.reopen(SCOPE, "nonexistent")):
        clearance.validate(record)
    if clearance.is_valid({**draft, "potential_spend": 1}):
        raise AssertionError("draft schema allowed a private commercial input")
    return {"prospect_records": 5, "clearance_records": 6, "private_field_rejected": True}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
