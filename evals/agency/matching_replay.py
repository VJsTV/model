"""Frozen synthetic comparison of matching lanes and constrained staffing."""

from collections import Counter
from hashlib import sha256
import json
from math import fsum, log2, sqrt
from pathlib import Path
from statistics import mean

from vjstv.agency.matching import (
    Artist, Authority, Basis, Description, Feature, Gate, GateDecision, Matcher, Mode, PairReview,
    Pin, Project, Quantity, Quote, Role, Scope, SemanticSignal,
)
from vjstv.agency.team_matching import TeamMatcher, TeamReview
from vjstv.contracts import Decision, EvidenceRef, Visibility, require_version


FIXTURE = Path(__file__).with_name("matching-cases.v1.json")
SCOPE = Scope("synthetic-agency", "fixture-manager")


def proof(key):
    return EvidenceRef(key, "fixture-v1", "fixture/matching", Visibility.PUBLIC, True)


def _features(items, name, basis):
    return tuple(Feature(term, basis, proof(f"{name}-{term}")) for term in items)


def _gear(data):
    return tuple(Quantity(key, value) for key, value in sorted(data.items()))


def load(fixture):
    require_version(fixture["schema_version"])
    artist_rows = {row["id"]: row for row in fixture["artists"]}
    project_rows = {row["id"]: row for row in fixture["projects"]}
    artists = {}
    for key, row in artist_rows.items():
        pin = Pin(SCOPE.tenant_id, key, "artist-v1", (proof(key),))
        artists[key] = Artist(
            pin, row["group"], _features(row["roles"], key, Basis.VERIFIED),
            _features(row["verified"], key, Basis.VERIFIED), _features(row["styles"], key, Basis.DECLARED),
            _features(row["preferences"], key, Basis.DECLARED),
            Description(row["text"], (proof(f"{key}-summary"),)),
        )
    projects = {}
    for key, row in project_rows.items():
        pin = Pin(SCOPE.tenant_id, key, "brief-v1", (proof(key),))
        roles = tuple(Role(
            seat["seat"], seat["role"], frozenset(seat["required"]), frozenset(seat.get("preferred", ())),
            (proof(f"{key}-{seat['seat']}"),), _gear(seat.get("equipment", {})),
        ) for seat in row["roles"])
        projects[key] = Project(
            pin, row["kind"], "FR", roles, _features(row["styles"], key, Basis.DECLARED),
            Description(row["text"], (proof(f"{key}-summary"),)), "EUR", row["budget"], row["fixed"],
            _gear(row.get("resources", {})),
        )

    def review(scope, project, artist, role):
        details = artist_rows[artist.pin.record_id]
        blocked = {details.get("blocked"), project_rows[project.pin.record_id].get("blocked")}
        checks = tuple(GateDecision(
            gate, Decision.DENY if gate.value in blocked else Decision.ALLOW,
            (proof(f"{project.pin.record_id}-{artist.pin.record_id}-{gate.value}"),),
        ) for gate in Gate)
        return PairReview(
            project.pin, artist.pin, role.seat_id, checks,
            Quote("EUR", details["fee"], details["travel"], 0, (proof(artist.pin.record_id + "-quote"),)),
            frozenset({artist.pin.record_id}), _gear(details.get("kit", {})),
        )

    authority = Authority(lambda scope, project, artist: scope == SCOPE,
                          lambda scope, ref: scope == SCOPE and ref.reviewed, review)
    return artists, projects, authority


def frozen_vectors(fixture):
    rows = {row["text"]: tuple(row["local_vector"]) for row in fixture["artists"] + fixture["projects"]}
    pin = sha256(json.dumps([fixture["semantic_axes"], rows], sort_keys=True).encode()).hexdigest()

    def compare(scope, a, b):
        if a.text not in rows or b.text not in rows:
            return None
        left, right = rows[a.text], rows[b.text]
        denom = sqrt(fsum(v * v for v in left) * fsum(v * v for v in right))
        return SemanticSignal(round(10_000 * fsum(x * y for x, y in zip(left, right, strict=True)) / denom),
                              "fixture:" + pin, (proof("frozen-semantic-vectors-v1"),))

    return compare, pin


def _dcg(values):
    return sum((2 ** value - 1) / log2(index + 2) for index, value in enumerate(values))


def _mean(values):
    items = [value for value in values if value is not None]
    return round(mean(items), 6) if items else None


def _rate(numerator, denominator):
    return round(numerator / denominator, 6) if denominator else None


def _rankings(engine, artists, projects, cases, mode):
    results = []
    for case in cases:
        key = case["anchor"]
        by_projects = case["direction"] == "projects"
        if by_projects:
            view = engine.match_projects(SCOPE, artists[key], projects.values(), mode=mode)
            key_name = "project_id"
            group = lambda item: projects[item["project_id"]].kind
        else:
            view = engine.shortlist_artists(SCOPE, projects[key], case["seat"], artists.values(), mode=mode)
            key_name = "artist_id"
            group = lambda item: artists[item["artist_id"]].group
        rows = view["recommendations"]
        keys = [row[key_name] for row in rows]
        judgments = case["judgments"]
        maximum = _dcg(sorted(judgments.values(), reverse=True)[:5])
        misses = sorted(judgments.keys() - set(keys))
        unsupported = [
            row[key_name] for row in rows if case.get("deny_all") or row[key_name] in case.get("deny", ())
            or not row["reasons"] or any(not item["citations"] for item in row["reasons"])
            or any(item["decision"] != "ALLOW" or not item["citations"] for item in row["eligibility"])
        ]
        results.append({
            "case": case["id"], "direction": case["direction"], "ranked_ids": keys,
            "judged_relevant": len(judgments), "missed_relevant_ids": misses,
            "recall_at_5": _rate(len(judgments) - len(misses), len(judgments)),
            "ndcg_at_5": _dcg([judgments.get(key, 0) for key in keys]) / maximum if maximum else None,
            "cold_start": case["cold_start"], "unsupported_ids": unsupported,
            "diversity_at_5": len({group(row) for row in rows}) / len(rows) if rows else None,
            "embedding_signal_count": sum(any(reason["signal"] == "local_embedding_similarity"
                                              for reason in row["reasons"]) for row in rows),
        })
    return results


def _greedy(engine, project, artists, mode, artist_data):
    chosen, cost, kit = set(), project.fixed_cost_minor, Counter()
    capacity = {item.resource_id: item.count for item in project.capacity}
    for role in project.roles:
        rows = engine.shortlist_artists(SCOPE, project, role.seat_id, artists.values(), mode=mode,
                                       limit=20)["recommendations"]
        for row in rows:
            key = row["artist_id"]
            details = artist_data[key]
            proposed = cost + details["fee"] + details["travel"]
            requirements = kit + Counter(details.get("kit", {})) + Counter({
                item.resource_id: item.count for item in role.equipment
            })
            if key in chosen or proposed > project.budget_minor or any(
                count > capacity.get(resource, 0) for resource, count in requirements.items()
            ):
                continue
            chosen.add(key)
            cost, kit = proposed, requirements
            break
    return len(chosen) == len(project.roles)


def _teams(fixture, engine, artists, projects, mode):
    optimizer = TeamMatcher(engine, review_team=lambda *_: TeamReview(Decision.ALLOW, (proof("fixture-calendar"),)))
    artist_data = {row["id"]: row for row in fixture["artists"]}
    project_data = {row["id"]: row for row in fixture["projects"]}
    team_cases = []
    for case in fixture["team_cases"]:
        project = projects[case["project"]]
        result = optimizer.staff_project(SCOPE, project, artists.values(), mode=mode)
        complete = next((team for team in result["teams"] if team["complete"]), None)
        proposed = {row["seat_id"]: row["artist_id"] for row in complete["assignments"]} if complete else {}
        costs = sum(artist_data[key]["fee"] + artist_data[key]["travel"] for key in proposed.values())
        kit = Counter()
        for role in project.roles:
            if key := proposed.get(role.seat_id):
                kit.update(artist_data[key].get("kit", {}))
                kit.update({item.resource_id: item.count for item in role.equipment})
        capacities = {item.resource_id: item.count for item in project.capacity}
        compatible = all(
            role.role_id in artist_data[key]["roles"] and role.required <= set(artist_data[key]["verified"])
            for role in project.roles if (key := proposed.get(role.seat_id)) is not None
        )
        valid = bool(proposed) and (
            set(proposed) == {row.seat_id for row in project.roles}
            and len(set(proposed.values())) == len(proposed)
            and costs + project.fixed_cost_minor <= project.budget_minor
            and all(value <= capacities.get(key, 0) for key, value in kit.items())
            and all(artist_data[key].get("blocked") is None for key in proposed.values())
            and project_data[case["project"]].get("blocked") is None
            and compatible
        )
        exact = case.get("expected_team")
        team_cases.append({
            "project": case["project"], "judged_feasible": case["feasible"], "found_complete_team": bool(proposed),
            "complete_team_verified": valid,
            "assignments_role_compatible": compatible if proposed else None,
            "greedy_found_complete_team": _greedy(engine, project, artists, mode, artist_data),
            "unsupported_complete_team": bool(proposed) and not (valid and case["feasible"]),
            "matches_expected_team": proposed == exact if exact else None,
            "unfilled_roles": result["unfilled_roles"], "search_complete": result["search_complete"],
            "assignments": proposed,
        })
    return team_cases


def _given(fixture, mode):
    artists, projects, authority = load(fixture)
    semantic, digest = frozen_vectors(fixture)
    engine = Matcher(authority, semantic=semantic if mode is Mode.LOCAL_EMBEDDING else None)
    rankings = _rankings(engine, artists, projects, fixture["ranking_cases"], mode)
    teams = _teams(fixture, engine, artists, projects, mode)
    return rankings, teams, digest


def _ranking_coverage(rows):
    returned = sum(len(row["ranked_ids"]) for row in rows)
    unsupported = sum(len(row["unsupported_ids"]) for row in rows)
    relevant = sum(row["judged_relevant"] for row in rows)
    missed = sum(len(row["missed_relevant_ids"]) for row in rows)
    return {
        "queries": len(rows), "judged_relevant": relevant, "missed_relevant_at_5": missed,
        "missed_relevant_rate_at_5": _rate(missed, relevant), "recommendations": returned,
        "supported_recommendation_rate": _rate(returned - unsupported, returned),
    }


def replay(fixture):
    results = {}
    changed_spend = fixture | {
        "artists": [row | {"advertiser_spend": 999_999_999 if number % 2 else 1}
                    for number, row in enumerate(fixture["artists"])],
        "projects": [row | {"advertiser_spend": 1000 * number}
                     for number, row in enumerate(fixture["projects"])],
    }
    for mode in Mode:
        ranks, teams, digest = _given(fixture, mode)
        positive = [row for row in ranks if row["recall_at_5"] is not None]
        cold = [row for row in positive if row["cold_start"]]
        supported_team = [row for row in teams if row["judged_feasible"]]
        unsupported = sum(len(row["unsupported_ids"]) for row in ranks) + sum(
            row["unsupported_complete_team"] for row in teams
        )
        alternative_ranks, alternative_teams, _ = _given(changed_spend, mode)
        invariant = (ranks, teams) == (alternative_ranks, alternative_teams)
        results[mode.value] = {
            "summary": {
                "recall_at_5": _mean(row["recall_at_5"] for row in positive),
                "ndcg_at_5": _mean(row["ndcg_at_5"] for row in positive),
                "cold_start_recall_at_5": _mean(row["recall_at_5"] for row in cold),
                "cold_start_ndcg_at_5": _mean(row["ndcg_at_5"] for row in cold),
                "diversity_at_5": _mean(row["diversity_at_5"] for row in ranks),
                "feasible_team_rate": _mean(row["complete_team_verified"] for row in supported_team),
                "greedy_feasible_team_rate": _mean(row["greedy_found_complete_team"] for row in supported_team),
                "unsupported_recommendations": unsupported, "spend_invariant": invariant,
                "ranking_cases": len(ranks), "positive_cases": len(positive), "cold_start_cases": len(cold),
                "team_cases": len(teams), "judged_feasible_team_cases": len(supported_team),
                "missed_feasible_team_cases": sum(not row["complete_team_verified"] for row in supported_team),
                "role_compatible_team_rate": _mean(row["assignments_role_compatible"] for row in teams),
                "expected_team_match_rate": _mean(row["matches_expected_team"] for row in teams),
                "coverage": {
                    "artist_to_project": _ranking_coverage([row for row in ranks if row["direction"] == "projects"]),
                    "project_to_artist": _ranking_coverage([row for row in ranks if row["direction"] == "artists"]),
                    "cold_start": _ranking_coverage(cold),
                },
                "embedding_recommendations": sum(row["embedding_signal_count"] for row in ranks),
            },
            "rankings": ranks, "teams": teams,
        }
    return {
        "schema_version": "1", "fixture": FIXTURE.name, "split": fixture["split"], "snapshot": fixture["snapshot"],
        "judgment_bundle_sha256": sha256(json.dumps(fixture, sort_keys=True).encode()).hexdigest(),
        "synthetic_vector_space_sha256": digest,
        "native_embedding": {"status": "NOT_EXECUTED", "reason": "no approved local weights for this replay"},
        "learned_reranking": {"status": "NOT_EXECUTED", "reason": "no approved labeled training or model evaluation data"},
        "results": results,
    }


if __name__ == "__main__":
    print(json.dumps(replay(json.loads(FIXTURE.read_bytes())), indent=2))
