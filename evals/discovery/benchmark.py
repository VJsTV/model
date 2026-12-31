"""Compare lexical and controlled semantic expansion on frozen synthetic judgments."""

from dataclasses import replace
import json
from math import log2
from pathlib import Path
from statistics import mean
from time import perf_counter_ns

from test_digital_assets import CatalogueFixture
from vjstv.contracts import require_version
from vjstv.discovery.assets import Compatibility, Kind, State, Technical
from vjstv.discovery.search import Discovery, Query


FIXTURE = Path(__file__).with_name("relevance.v1.json")


def load(fixture):
    require_version(fixture["schema_version"])
    local = CatalogueFixture()
    assets = []
    for row in fixture["assets"]:
        kind = Kind(row["kind"])
        tech = {
            Kind.LOOP: local.asset.technical,
            Kind.TEXTURE: Technical("png", size=(2048, 2048), alpha=True),
            Kind.SHADER: Technical("glsl", compatibility=(Compatibility("touchdesigner", (2, 0, 0)),)),
            Kind.PROJECT: Technical("toe", compatibility=(Compatibility("touchdesigner", (2, 0, 0)),)),
        }[kind]
        key = row["id"]
        assets.append(replace(
            local.asset, asset_id=key, edition_id=f"edition-{key}", creator_id=row["creator"],
            title=row["title"], description="Synthetic audiovisual asset.", kind=kind, technical=tech,
            evidence=local.evidence(key), state=State(row.get("state", "active")),
            themes=tuple(row["themes"]),
            preview=local.obj(f"preview-{key}", f"p-{key}".encode()),
            download=local.obj(f"master-{key}", row.get("master", key).encode()),
        ))
    local.select((replace(local.pack, assets=tuple(assets)),))
    expired = {row["id"] for row in fixture["assets"] if row.get("expired")}
    terms = tuple(
        replace(term, expires_at=local.now) if term.agreement_id.removesuffix("-preview") in expired
        else term for term in local.policy.terms
    )
    local.policy = replace(local.policy, generation=local.policy.generation + 1, terms=terms)
    vocab = tuple(tuple(group) for group in fixture["vocabulary"])
    return local, Discovery(local.catalogue, clock=lambda: local.now, concepts=vocab)


def query_for(row, hybrid):
    options = dict(row["query"])
    if "kind" in options:
        options["kind"] = Kind(options["kind"])
    if "application" in options:
        name, version = options["application"]
        options["application"] = name, tuple(version)
    return Query("FI", hybrid=hybrid, **options)


def _dcg(grades):
    return sum((2 ** grade - 1) / log2(rank + 2) for rank, grade in enumerate(grades))


def run(fixture, *, timings=False):
    _, discovery = load(fixture)
    comparison = {}
    for mode in ("lexical", "hybrid"):
        cases = []
        for row in fixture["cases"]:
            query = query_for(row, mode == "hybrid")
            start = perf_counter_ns()
            report = discovery.search(query)
            elapsed = (perf_counter_ns() - start) / 1e6
            assets = [hit["asset"] for hit in report["organic"]]
            keys = [asset["asset_id"] for asset in assets]
            grades = row["relevant"]
            ideal = _dcg(sorted(grades.values(), reverse=True)[:10])
            case = {
                "case": row["name"], "ranked_ids": keys,
                "recall_at_10": len(set(keys) & grades.keys()) / len(grades) if grades else None,
                "ndcg_at_10": _dcg([grades.get(key, 0) for key in keys]) / ideal if ideal else None,
                "no_result": not keys,
                "unique_creators": len({asset["creator_id"] for asset in assets}),
            }
            if timings:
                case["local_search_ms"] = elapsed
            cases.append(case)
        summary = {name: mean(case[name] for case in cases if case[name] is not None)
                   for name in ("recall_at_10", "ndcg_at_10", "no_result")}
        comparison[mode] = {"summary": summary, "cases": cases}
    return {"schema_version": "1", "fixture": FIXTURE.name, "comparison": comparison}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timings", action="store_true")
    options = parser.parse_args()
    print(json.dumps(run(json.loads(FIXTURE.read_bytes()), timings=options.timings), indent=2))
