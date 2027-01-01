"""Bounded exact team search over independently reviewed matching pairs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ..contracts import ContractError, Decision, EvidenceRef
from .matching import (
    Artist, Matcher, Mode, PairReview, Project, Scope, _Scored, _artist_order,
    _demand, _refs, _unique, _validate, citations,
)


@dataclass(frozen=True, slots=True)
class TeamReview:
    """Current availability for this exact revision, composition and evidence."""

    decision: Decision
    evidence: tuple[EvidenceRef, ...]

    def __post_init__(self):
        if not isinstance(self.decision, Decision):
            raise ContractError("invalid multi-person availability decision")
        _refs(self.evidence)


@dataclass(frozen=True, slots=True)
class _Solution:
    assignments: tuple[_Scored, ...]
    review: TeamReview
    total: int

    def order(self):
        return (-len(self.assignments), -sum(item.score for item in self.assignments), self.total,
                tuple((row.role.seat_id, row.artist.pin.record_id) for row in self.assignments))


class TeamMatcher:
    def __init__(
        self, matcher: Matcher, *,
        review_team: Callable[[Scope, Project, tuple[PairReview, ...]], TeamReview | None],
    ):
        self.matcher = matcher
        self.review_team = review_team

    def _review(self, scope, project, rows):
        try:
            review = self.review_team(scope, project, tuple(row.assessment.review for row in rows))
        except Exception:
            return None
        if isinstance(review, TeamReview) and self.matcher.authority.current(scope, review.evidence):
            return review
        return None

    def staff_project(
        self, scope: Scope, project: Project, artists: Iterable[Artist], *,
        mode: Mode = Mode.RULES, limit: int = 3, max_nodes: int = 50_000,
    ) -> dict:
        """Maximize coverage, then evidence score, then remaining budget. Never book a team."""
        _validate(scope, mode, limit)
        if not isinstance(project, Project) or type(max_nodes) is not int or not 1 <= max_nodes <= 200_000:
            raise ContractError("invalid bounded team staffing request")
        empty = {
            "schema_version": "1", "project_id": None, "project_revision": None, "mode": mode.value,
            "status": "needs_review", "teams": [], "unfilled_roles": [],
            "search_complete": True, "nodes_examined": 0, "rejected": [],
        }
        if project.pin.tenant_id != scope.tenant_id or not self.matcher.authority.current(scope, project.pin.evidence):
            return empty

        people = _unique(artists, Artist, scope)
        slots, rejected = [], []
        for role in project.roles:
            options = []
            for artist in people:
                result = self.matcher._candidate(scope, project, artist, role, mode)
                if result is None or not self.matcher._current(scope, result):
                    continue
                if result.assessment.decision is Decision.ALLOW:
                    options.append(result)
                else:
                    rejected.append(result)
            slots.append((role.seat_id, tuple(sorted(options, key=_artist_order))))
        # Search scarce seats first. Stable tie-breaks make fixture outputs reproducible.
        slots.sort(key=lambda slot: (len(slot[1]), slot[0]))
        if not any(options for _, options in slots) and not rejected:
            return empty
        capacity = {row.resource_id: row.count for row in project.capacity}
        solutions = []
        examined = 0
        truncated = False
        unknown_team = False

        def search(index, selected, assigned, used_people, kit, cost):
            nonlocal examined, truncated, unknown_team
            if examined >= max_nodes:
                truncated = True
                return
            examined += 1
            if len(solutions) == limit and len(selected) + len(slots) - index < len(solutions[-1].assignments):
                return
            if index == len(slots):
                if not selected:
                    return
                ordered = tuple(sorted(selected, key=lambda row: row.role.seat_id))
                verdict = self._review(scope, project, ordered)
                if verdict is None or verdict.decision is Decision.REVIEW:
                    unknown_team = True
                    return
                if verdict.decision is Decision.ALLOW:
                    solutions.append(_Solution(ordered, verdict, cost))
                    solutions.sort(key=_Solution.order)
                    del solutions[limit:]
                return
            _, options = slots[index]
            for option in options:
                review = option.assessment.review
                artist_id = option.artist.pin.record_id
                if artist_id in assigned or used_people & review.people:
                    continue
                proposed = cost + review.quote.total
                if proposed > project.budget_minor:
                    continue
                required = kit + _demand(option.role, review)
                if any(count > capacity.get(key, 0) for key, count in required.items()):
                    continue
                search(index + 1, (*selected, option), assigned | {artist_id}, used_people | review.people,
                       required, proposed)
                if truncated:
                    return
            search(index + 1, selected, assigned, used_people, kit, cost)

        if project.budget_minor is not None and project.fixed_cost_minor is not None:
            if project.fixed_cost_minor <= project.budget_minor:
                search(0, (), set(), set(), Counter(), project.fixed_cost_minor)
        else:
            unknown_team = True
        valid = []
        changed = False
        for found in solutions:
            if all(self.matcher._current(scope, row) for row in found.assignments) and (
                self._review(scope, project, found.assignments) == found.review
            ) and all(self.matcher._current(scope, row) for row in found.assignments):
                valid.append(found)
            else:
                changed = True
        rejected = [row for row in rejected if self.matcher._current(scope, row)]
        if not self.matcher.authority.current(scope, project.pin.evidence) or not valid and not rejected and not any(
            self.matcher._current(scope, row) for _, options in slots for row in options
        ):
            return empty
        teams = [{
            "assignments": [row.wire() for row in found.assignments],
            "team_citations": citations(found.review.evidence),
            "complete": len(found.assignments) == len(slots),
        } for found in valid]
        covered = {row.role.seat_id for row in valid[0].assignments} if valid else set()
        unfilled = sorted({row.seat_id for row in project.roles} - covered)
        if valid and not unfilled:
            status = "complete_for_review"
        elif truncated or changed or unknown_team or any(row.assessment.decision is Decision.REVIEW for row in rejected):
            status = "needs_review"
        else:
            status = "no_complete_team"
        return {
            "schema_version": "1", "project_id": project.pin.record_id, "project_revision": project.pin.revision,
            "mode": mode.value, "status": status, "search_complete": not truncated and not changed,
            "nodes_examined": examined, "teams": teams, "unfilled_roles": unfilled,
            "rejected": [
                {"artist_id": row.artist.pin.record_id, "seat_id": row.role.seat_id,
                 "decision": row.assessment.decision.value,
                 "issues": [trace.to_wire() for trace in row.assessment.trace if trace.decision is not Decision.ALLOW]}
                for row in rejected
            ],
        }


def calendar_team_review(ledger, plan_for, evidence_for, *, equipment_group=None):
    """Check every person and required equipment unit against the read-only calendar."""
    def review(scope, project, rows):
        from .calendar import Plan, ResourceKind

        plan = plan_for(scope, project, rows)
        people = {person for row in rows for person in row.people}
        if (
            not isinstance(plan, Plan) or (plan.tenant_id, plan.project_id, plan.project_revision)
            != (scope.tenant_id, project.pin.record_id, project.pin.revision)
            or {item.resource.resource_id for item in plan.demands if item.resource.kind is ResourceKind.PERSON}
            != people
        ):
            return None
        by_seat = {role.seat_id: role for role in project.roles}
        required = Counter()
        for row in rows:
            if row.project != project.pin or row.seat_id not in by_seat:
                return None
            required.update(_demand(by_seat[row.seat_id], row))
        if required:
            # Each physical unit can satisfy only one equipment group in an availability plan.
            scheduled = Counter(
                item.resource.resource_id if equipment_group is None
                else equipment_group(scope, project, item.resource)
                for item in plan.demands if item.resource.kind is ResourceKind.EQUIPMENT
            )
            if any(scheduled[key] < count for key, count in required.items()):
                return None
        availability = ledger.availability(scope.principal, plan)
        decision = {"available": Decision.ALLOW, "unavailable": Decision.DENY}.get(availability, Decision.REVIEW)
        evidence = evidence_for(scope, project, plan)
        return TeamReview(decision, evidence) if evidence else None

    return review
