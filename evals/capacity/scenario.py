"""Calculate an auditable operating-cost scenario and a separate concurrency estimate."""
from argparse import ArgumentParser
from dataclasses import asdict
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from vjstv.contracts import opaque_id, require_version
from vjstv.metrics.capacity import Resources, estimate_capacity
from vjstv.metrics.costs import Scenario

ROOT = Path(__file__).resolve().parent


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--scenario",type=Path,default=ROOT/"planning-scenario.v1.json")
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    with args.scenario.open("rb") as file:
        payload=file.read(262145)
    if len(payload) > 262144:
        parser.error("scenario exceeds the input limit")
    raw=json.loads(payload)
    if not isinstance(raw,dict) or raw.keys() != {"schema_version","cost_scenario","capacity_profiles"}:
        parser.error("invalid planning scenario")
    require_version(raw["schema_version"])
    if not isinstance(raw["capacity_profiles"],dict) or not 1 <= len(raw["capacity_profiles"]) <= 64:
        parser.error("invalid capacity profiles")
    scenario=Scenario.parse(raw["cost_scenario"])
    capacity={}
    for key,profile in raw["capacity_profiles"].items():
        opaque_id(key,"capacity profile")
        if (not isinstance(profile,dict) or profile.keys() != {"inputs","basis"}
                or not isinstance(profile["basis"],str) or not 1 <= len(profile["basis"]) <= 256):
            parser.error("invalid profile basis or capacity inputs")
        inputs=profile["inputs"]
        if inputs is None:
            capacity[key]={"status":"NOT_EXECUTED","basis":profile["basis"]}
            continue
        values=estimate_capacity(Resources(**inputs["available"]),Resources(**inputs["per_request"]),
            slots=inputs["slots"],service_seconds=inputs["service_seconds"],target_occupancy=inputs["target_occupancy"],
            offered_requests_per_hour=inputs["offered_requests_per_hour"])
        capacity[key]={"status":"ESTIMATED","basis":profile["basis"],**asdict(values)}
    report={"schema_version":"1","scenario_digest":sha256(payload).hexdigest(),"cost":scenario.calculate(),"capacity":capacity}

    def encode(value):
        if isinstance(value,Decimal):
            return format(value,"f")
        raise TypeError("unexpected scenario result")

    data=json.dumps(report,indent=2,sort_keys=True,default=encode,allow_nan=False)+"\n"
    if args.output:
        args.output.write_text(data,encoding="utf-8")
    else:
        print(data,end="")


if __name__ == "__main__":
    main()
