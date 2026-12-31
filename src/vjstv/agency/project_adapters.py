"""Read-only adapters to independently versioned agency and finance capabilities."""
from __future__ import annotations

from ..contracts import ContractError, Decision
from .project_proposals import _summary, digest
from .projects import ProjectDenied, Scope, Step, View


def qualified_brief(scope, brief, evidence):
    """Admit an exact normalized brief with identified project scope."""
    from .briefs import BriefRevision, Field

    if (not isinstance(scope, Scope) or not isinstance(brief, BriefRevision)
            or brief.project_id != scope.project or brief.revision != evidence.source_revision
            or not evidence.reviewed or not brief.sources
            or any(brief.get(field) is None for field in (Field.DELIVERABLES, Field.CREW, Field.BUDGET))):
        raise ProjectDenied()
    return evidence


def shortlist_artifact(state, matcher, matching_scope, project, candidates, actor_for):
    """Pin only a complete team with the planned reviewer identities."""
    from .matching import Project

    if (not isinstance(project, Project) or matching_scope.tenant_id != state.scope.tenant
            or (project.pin.tenant_id, project.pin.record_id, project.pin.revision)
            != (state.scope.tenant, state.scope.project, state.plan.brief.source_revision)):
        raise ProjectDenied()
    result = matcher.staff_project(matching_scope, project, candidates, limit=20)
    if result["status"] != "complete_for_review" or not result["search_complete"]:
        raise ProjectDenied()
    for team in result["teams"]:
        selected = frozenset(actor_for(row["artist_id"]) for row in team["assignments"])
        if (team["complete"] and len(team["assignments"]) == len(state.plan.artists)
                and selected == frozenset(state.plan.artists)):
            return digest({"tenant": state.scope.tenant, "project": state.scope.project, "revision": state.revision,
                           "brief": state.plan.brief.source_revision, "team": team})
    raise ProjectDenied()


def availability_artifact(state, ledger, principal, plan, resources_for, milestone_for, shortlist):
    """Probe the exact calendar and verify that it covers the selected team and production windows."""
    from .calendar import Availability, Plan, ResourceKind

    if (not isinstance(plan, Plan) or (plan.tenant_id, plan.project_id, plan.project_revision)
            != (state.scope.tenant, state.scope.project, state.plan.brief.source_revision)):
        raise ProjectDenied()
    people = {item.resource.resource_id for item in plan.demands if item.resource.kind is ResourceKind.PERSON}
    if people != set().union(*(set(resources_for(actor)) for actor in state.plan.artists)):
        raise ProjectDenied()
    milestones = {row.id: row for row in state.plan.milestones}
    for block in plan.blocks:
        milestone = milestones.get(milestone_for(block.phase))
        if milestone is None or block.window.start < milestone.starts_at or block.window.end > milestone.due_at:
            raise ProjectDenied()
    if ledger.availability(principal, plan) is not Availability.AVAILABLE:
        raise ProjectDenied()
    return digest({"revision": state.revision, "shortlist": shortlist, "calendar_plan": plan.fingerprint})


def current_inputs(shortlist_for, availability_for):
    """Recompute approved artifacts using the host's read-only service identities."""
    def current(scope, actor, state):
        shortlist = shortlist_for(state)
        return (scope == state.scope and shortlist == state.shortlist.operation.artifact
                and availability_for(state, shortlist) == state.availability.operation.artifact)
    return current


def agency_project_access(policy, contexts_for, subjects_for, current_revision, role_for):
    """Reuse current AgencyPolicy grants for each affected subject and exact project revision."""
    from .policy import Action, AgencyContext, Field, Purpose, Role

    def authorize(scope, actor, revision, operation):
        if current_revision(scope) != revision:
            return Decision.DENY
        role = role_for(scope, actor)
        if operation is View.MANAGER:
            required_role, action, fields = Role.MANAGER, Action.READ, {Field.BRIEF, Field.FEES}
        elif operation is View.CLIENT_DRAFT:
            required_role, action, fields = Role.CLIENT, Action.READ, {Field.BRIEF}
        elif operation is Step.ARTIST_REVIEW or operation is Step.DECLINE and role is Role.ARTIST:
            required_role, action, fields = Role.ARTIST, Action.DRAFT, {Field.BRIEF, Field.FEES}
        elif operation is Step.INTERNAL_REVIEW:
            required_role, action, fields = Role.REVIEWER, Action.APPROVE, {Field.BRIEF, Field.FEES}
        elif operation in {Step.CLIENT_REVIEW, Step.ACCEPT, Step.FINAL_ACCEPT} or (
            operation is Step.DECLINE and role is Role.CLIENT
        ):
            required_role, action, fields = Role.CLIENT, Action.REVIEW, {Field.BRIEF}
        elif operation is Step.DECLINE:
            required_role, action, fields = Role.REVIEWER, Action.REVIEW, {Field.BRIEF}
        elif operation is Step.DELIVER:
            if role not in {Role.ARTIST, Role.MANAGER}:
                return Decision.DENY
            required_role, action, fields = role, Action.DRAFT, {Field.BRIEF}
        elif isinstance(operation, Step):
            required_role, action, fields = Role.MANAGER, Action.DRAFT, {Field.BRIEF, Field.FEES}
        else:
            return Decision.DENY
        if role is not required_role:
            return Decision.DENY
        subjects = frozenset(subjects_for(scope, actor, revision, operation))
        contexts = tuple(contexts_for(scope, actor, revision, operation, action, frozenset(fields)))
        if not subjects or any(not isinstance(item, AgencyContext) for item in contexts):
            return Decision.DENY
        if subjects != {item.subject_id for item in contexts} or len(contexts) != len(subjects):
            return Decision.DENY
        for context in contexts:
            if ((context.tenant_id, context.project_id, context.actor_id, context.purpose)
                    != (scope.tenant, scope.project, actor, Purpose.MATCHING)
                    or not fields <= context.field_scope
                    or policy.authorize(actor, context, action).result is not Decision.ALLOW):
                return Decision.DENY
        return Decision.ALLOW if current_revision(scope) == revision else Decision.DENY
    return authorize


def commercial_scenarios(proposal, period_start, period_end, *, rights_cleared):
    """Evaluate the same fixed assumptions with the commercial scenario engine, per currency."""
    from ..commercial.scenario import (
        BPS, CURRENCIES, INPUTS, Delivery, Estimate, Offer, Recognition, Rights, Scenario, Source, SourceKind,
        SponsorConflict, evaluate,
    )

    reports = []
    for row in _summary(item.fee for item in proposal.fees):
        currency = row["currency"]
        if currency not in CURRENCIES:
            raise ContractError("currency is unavailable in the commercial scenario engine")
        assumptions = dict.fromkeys(INPUTS, 0)
        production = [row[f"{key}_minor"] for key in ("crew", "travel", "contingency")]
        assumptions.update(
            opportunities=1, conversion_bps=BPS, price_minor=row["client_charge_minor"],
            delivery_bps=BPS, work_incurred_bps=BPS, creator_fixed_minor=row["artist_net_minor"],
            production_fixed_minor=None if any(value is None for value in production) else sum(production),
            rights_fixed_minor=row["usage_minor"],
        )
        source = Source(SourceKind.REVIEWED, proposal.evidence.evidence_id, proposal.evidence.source_revision,
                        proposal.valued_on)
        scenario = Scenario(
            proposal.scope.project, Offer.COMMISSIONED_AV, Recognition.PRINCIPAL, Delivery.PLANNED,
            Rights.CLEARED_FOR_SCENARIO if rights_cleared is True else Rights.UNKNOWN,
            SponsorConflict.NOT_APPLICABLE, currency, proposal.valued_on, period_start, period_end, "project",
            {"reviewed-proposal": source},
            {name: None if value is None else Estimate(value, "reviewed-proposal")
             for name, value in assumptions.items()},
        )
        reports.append(evaluate(scenario))
    return reports
