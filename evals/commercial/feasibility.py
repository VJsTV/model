"""Reproduce the commercial scenario comparison without a provider connection."""

import argparse
import json
from pathlib import Path

from vjstv.commercial.reconciliation import CashEvent, reconcile
from vjstv.commercial.scenario import Estimate, Scenario, compare, evaluate, sensitivity
from vjstv.contracts import require_version


FIXTURE = Path(__file__).with_name("feasibility.v1.json")


def scenario_for(fixture, profile_name, scenario_id, changes, *, central=True, **states):
    profile = fixture["profiles"][profile_name]
    raw = {
        "schema_version": "1",
        "scenario_id": scenario_id,
        **{key: fixture[key] for key in ("currency", "as_of", "period_start", "period_end")},
        **{key: profile[key] for key in ("offer", "unit", "recognition", "sponsor_conflict")},
        "delivery": "planned",
        "rights": "cleared_for_scenario",
        "sources": {"illustration": fixture["source"]},
        **states,
    }
    inputs = dict(fixture["common_inputs"])
    if central:
        inputs.update(profile["central"])
    inputs.update(changes)
    raw["inputs"] = {
        key: {"value": value, "source_id": "illustration"} if value is not None else None
        for key, value in inputs.items()
    }
    return Scenario.parse(raw)


def settlement_case(fixture):
    row = fixture["reconciliation"]
    scenario = scenario_for(fixture, row["profile"], row["scenario_id"], row["inputs"],
                            central=False, delivery="complete")
    return scenario, tuple(CashEvent.parse(event) for event in row["events"])


def run(fixture):
    require_version(fixture["schema_version"])
    portfolio, summary = {}, {}
    for name, profile in fixture["profiles"].items():
        centre = scenario_for(fixture, name, f"{name}-central", {})
        alternatives = (
            scenario_for(fixture, name, f"{name}-low", profile["low"]),
            scenario_for(fixture, name, f"{name}-high", profile["high"]),
            scenario_for(fixture, name, f"{name}-market-unknown",
                         {"opportunities": None, "price_minor": None, "conversion_bps": None}, rights="unknown"),
        )
        portfolio[name] = compare(centre, alternatives)
        rows = [item["scenario"] for item in portfolio[name]["comparisons"]]
        summary[name] = {
            "low_contribution_minor": rows[0]["contribution_minor"],
            "central_contribution_minor": portfolio[name]["baseline"]["contribution_minor"],
            "high_contribution_minor": rows[1]["contribution_minor"],
            "unknown_market_contribution_minor": rows[2]["contribution_minor"],
        }
    campaigns = {
        row["name"]: evaluate(scenario_for(
            fixture, row["profile"], row["name"], row["inputs"],
            **{name: row[name] for name in ("delivery", "rights", "sponsor_conflict") if name in row},
        )) for row in fixture["campaigns"]
    }
    sweeps = {
        f"{row['profile']}/{row['parameter']}": sensitivity(
            scenario_for(fixture, row["profile"], f"{row['profile']}-sweep", {}),
            row["parameter"], (Estimate(value, "illustration") for value in row["values"]),
        ) for row in fixture["sensitivities"]
    }
    scenario, events = settlement_case(fixture)
    return {
        "schema_version": "1",
        "fixture": FIXTURE.name,
        "source_kind": fixture["source"]["kind"],
        "currency": fixture["currency"],
        "as_of": fixture["as_of"],
        "summary": summary,
        "portfolio": portfolio,
        "campaigns": campaigns,
        "sensitivities": sweeps,
        "settlement_rehearsal": reconcile(scenario, events),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    options = parser.parse_args()
    print(json.dumps(run(json.loads(options.fixture.read_bytes())), indent=2))
