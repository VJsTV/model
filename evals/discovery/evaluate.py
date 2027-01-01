"""Reproduce the offline relevance and source-coverage comparisons."""

from argparse import ArgumentParser
from collections import defaultdict
from contextlib import contextmanager, closing
from dataclasses import asdict, dataclass
from datetime import date
import json
from math import log2
from pathlib import Path

from vjstv.catalog import Access, Catalog
from vjstv.catalog.contracts import Key, Kind, Snapshot
from vjstv.catalog.search import Mode, Query, discover
from vjstv.catalog.semantic import BrokerTextSimilarity
from vjstv.contracts import ContractError, EvidenceRef, Visibility, require_version
from vjstv.identity import IdentityAccess, IdentityIndex
from vjstv.identity.contracts import IdentitySnapshot, fingerprint, wire
from vjstv.identity.review import ReviewJournal
from vjstv.studios import ProductionAccess, ProductionIndex, Role


EVAL_PATH = Path(__file__).with_name("audiovisual-relevance.v1.json")
INDUSTRY_PATH = EVAL_PATH.with_name("industry-relevance.v1.json")
FIXTURES = EVAL_PATH.parents[2] / "tests" / "fixtures"


def _read(path):
    return json.loads(path.read_bytes())


def _allow(_):
    return True


@contextmanager
def _catalogue(pack):
    snapshot = Snapshot.parse(_read(FIXTURES / "audiovisual-graph.v1.json"))
    if snapshot.revision != pack["catalogue_revision"]:
        raise ContractError("relevance fixture catalogue revision mismatch")
    identity = IdentitySnapshot.parse(_read(FIXTURES / "creative-identities.v1.json"))
    production = ProductionIndex.parse(identity, _read(FIXTURES / "creative-production.v1.json"))
    blocked = set()

    def evidence(ref):
        return ref.evidence_id not in blocked

    def restriction(row):
        return evidence(row.proof.evidence)

    with (
        closing(Catalog()) as catalog,
        closing(
            ReviewJournal(
                ":memory:", identity, review_verified=lambda _: False, evidence_allowed=evidence
            )
        ) as history,
    ):
        receipt = catalog.replace(snapshot, expected_generation=0, store_allowed=evidence)
        day = date.fromisoformat(pack["as_of"])
        identity_view = IdentityIndex(identity, history).view(
            IdentityAccess(_allow, evidence), as_of=day
        )
        creative = production.view(
            identity_view, ProductionAccess(_allow, _allow, _allow, restriction, restriction)
        )
        access = Access(_allow, _allow, _allow, evidence, _allow, restriction)
        yield catalog, creative, access, day, receipt, blocked


@dataclass(frozen=True)
class Judgment:
    case_id: str
    category: str
    found: tuple[str, ...]
    relevance: dict[str, int]
    cited: int
    disallowed_evidence: int
    supported_roles: int
    supported_productions: int


def _dcg(grades):
    return sum((2**grade - 1) / log2(rank + 2) for rank, grade in enumerate(grades))


def _mean(values):
    return round(sum(values) / len(values), 6) if values else None


def _metrics(cases, k):
    recall, ndcg, mrr = [], [], []
    negative = []
    for case in cases:
        if not case.relevance:
            negative.append(not case.found)
            continue
        grades = [case.relevance.get(key, 0) for key in case.found]
        relevant_ranks = [index for index, grade in enumerate(grades, 1) if grade]
        recall.append(len(relevant_ranks) / len(case.relevance))
        ndcg.append(_dcg(grades) / _dcg(sorted(case.relevance.values(), reverse=True)[:k]))
        mrr.append(1 / relevant_ranks[0] if relevant_ranks else 0)
    hits = sum(len(case.found) for case in cases)
    return {
        "cases": len(cases),
        "positive_cases": len(recall),
        "abstention_cases": len(negative),
        f"recall_at_{k}": _mean(recall),
        f"ndcg_at_{k}": _mean(ndcg),
        f"mrr_at_{k}": _mean(mrr),
        "correct_abstention_rate": _mean(negative),
        "no_result_rate": _mean([not case.found for case in cases]),
        "citation_rate": round(sum(case.cited for case in cases) / hits, 6) if hits else None,
        "disallowed_evidence_hits": sum(case.disallowed_evidence for case in cases),
        "mean_distinct_credited_roles": _mean([case.supported_roles for case in cases if case.supported_roles]),
        "mean_distinct_credited_productions": _mean(
            [case.supported_productions for case in cases if case.supported_productions]),
    }


def _compare_inventory(visible, inventories):
    comparisons = {}
    for inventory_name, rows in inventories.items():
        source = {Key.parse(row) for row in rows}
        # Compare over the published collection types declared in that inventory.
        kinds = {key.kind for key in source}
        graph_keys = {key for key in visible if key.kind in kinds}
        comparisons[inventory_name] = {
            "unique_source_ids": len(source),
            "eligible_graph_ids_in_collection_kinds": len(graph_keys),
            "overlap": len(graph_keys & source),
            "source_only": [wire(key) for key in sorted(source - graph_keys)],
            "eligible_graph_only": [wire(key) for key in sorted(graph_keys - source)],
        }
    return comparisons


class _FixtureRouter:
    def __init__(self, spaces, digest):
        self.spaces = spaces
        self.digest = digest

    def infer(self, request):
        tag = self.spaces.get(request["prompt"], 0)
        return {"status": "completed", "model_digest": self.digest, "output": [1.0, 0.0] if tag else [0.0, 1.0]}


def evaluate(pack=None, *, include_semantic=False):
    if pack is None:
        pack = _read(EVAL_PATH)
    require_version(pack["schema_version"])
    k = pack["k"]
    reports = {}
    details = {}
    with _catalogue(pack) as (catalog, creative, access, day, receipt, blocked):
        initial = catalog.read(access, as_of=day, creative=creative)
        profiles = [(mode.value, mode, None) for mode in Mode]
        if include_semantic:
            digest = "sha256:" + "e" * 64
            proof = EvidenceRef("fixture:industry-encoder", "1", "fixture:public", Visibility.PUBLIC, True)
            tags = pack["semantic_fixture"]
            semantic = BrokerTextSimilarity(_FixtureRouter(tags, digest), digest, proof,
                                             lambda text: text in pack["semantic_queries"], access.evidence, 2)
            profiles.append(("hybrid_fixture_embeddings", Mode.HYBRID, semantic))
        for name, mode, semantic in profiles:
            cases = []
            groups = defaultdict(list)
            max_indexed = 0
            for row in pack["cases"]:
                blocked.clear()
                blocked.update(row.get("denied_evidence", ()))
                query = Query(
                    row["query"],
                    Kind(row.get("kind", "person")),
                    mode,
                    k,
                    role=Role(row["role"]) if "role" in row else None,
                    since=date.fromisoformat(row["since"]) if "since" in row else None,
                    features=tuple(Key.parse(item) for item in row.get("features", ())),
                )
                response = discover(catalog, query, access, as_of=day, creative=creative, semantic=semantic)
                credit_links = tuple(path.links[0] for hit in response.hits for path in hit.experience)
                max_indexed = max(max_indexed, response.indexed_labels)
                judgment = Judgment(
                    row["id"],
                    row["class"],
                    tuple(hit.key.id for hit in response.hits),
                    row["relevance"],
                    sum(bool(hit.evidence) for hit in response.hits),
                    sum(
                        any(not access.evidence(ref) for ref in hit.evidence)
                        for hit in response.hits
                    ),
                    len({link.role for link in credit_links if link.role}),
                    len({link.target for link in credit_links}),
                )
                cases.append(judgment)
                groups[judgment.category].append(judgment)
            reports[name] = {
                **_metrics(cases, k),
                "peak_authorized_fts_labels": max_indexed,
                "by_class": {
                    category: _metrics(items, k) for category, items in sorted(groups.items())
                },
            }
            details[name] = [asdict(item) for item in cases]
    return {
        "schema_version": "1",
        "fixture": INDUSTRY_PATH.name if include_semantic else EVAL_PATH.name,
        "catalogue_revision": receipt.revision,
        "catalogue_digest": receipt.digest,
        "judgment_digest": fingerprint(pack),
        "as_of": pack["as_of"],
        "k": k,
        "stored": asdict(receipt.stored),
        "eligible": asdict(initial.coverage),
        "inventories": _compare_inventory(initial.nodes, pack["source_inventories"]),
        "metrics": reports,
        "queries": details,
    }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--query", help="Run an example query against the synthetic catalogue")
    parser.add_argument("--industry", action="store_true", help="Score the expanded synthetic industry fixture")
    parser.add_argument("--kind", choices=list(Kind), default=Kind.PERSON)
    parser.add_argument("--mode", choices=list(Mode), default=Mode.HYBRID)
    args = parser.parse_args()
    if args.query is None:
        report = evaluate(_read(INDUSTRY_PATH), include_semantic=True) if args.industry else evaluate()
    else:
        with _catalogue(_read(EVAL_PATH)) as (catalog, creative, access, day, _, _):
            query = Query(args.query, Kind(args.kind), Mode(args.mode))
            report = discover(catalog, query, access, as_of=day, creative=creative).to_wire()
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
