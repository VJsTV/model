"""Reproduce the synthetic sponsorship comparison and redacted draft."""
from dataclasses import replace
import json

from test_sponsor_inventory import BUYER, NOW, Fixture
from test_sponsor_packages import FIXTURE, rates
from vjstv.partnerships.packages import Packages, Rate, Request, totals


def run():
    data = json.loads(FIXTURE.read_text())
    fixture = Fixture()
    fixture.load()
    try:
        # The fixture evidence is synthetic and approved within this replay scope.
        reviewed_rates = tuple(Rate.parse(row) for row in data["rates"])
        service = Packages(
            fixture.inventory, rate_source=lambda *_: reviewed_rates, authorize=lambda *_: True,
            evidence_current=lambda *_: True, campaign_current=lambda *_: True, verify_proposal=lambda *_: True,
            clock=lambda: NOW,
        )
        request = Request.parse(data["request"])
        comparison = service.compare(BUYER, request)
        options = [{"kind": item.kind.value, "slots": [row.slot.id for row in item.lines],
                    "fee_minor": totals(item.lines)["price_minor"],
                    "contribution_minor": totals(item.lines)["contribution_minor"]} for item in comparison.options]
        if options != data["expected"]:
            raise AssertionError("synthetic package options changed")
        draft = service.client_draft(BUYER, comparison.options[-1])
        if draft["historical_measurements"] or "contribution_minor" in draft:
            raise AssertionError("unsupported audience figure or private margin in client draft")
        reviewed_rates = tuple(replace(row, production_minor=50_000) for row in rates())
        losses = service.compare(BUYER, request)
        if losses.options:
            raise AssertionError("loss-making fixture yielded a proposal")
        return {"schema_version": "1", "fixture": "synthetic_sponsorship_packages", "currency": request.currency,
                "options": options, "historical_measurements_in_new_brand_draft": 0,
                "loss_making_options_offered": len(losses.options)}
    finally:
        fixture.inventory.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
