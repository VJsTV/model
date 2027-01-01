"""Read-only projections from owned agency, calendar, and local ML contracts."""

from __future__ import annotations

from ..contracts import ContractError, Decision, EvidenceRef, Visibility
from .matching import (
    Artist, Basis, Description, Feature, Gate, GateDecision, Pin, Project, Role, SemanticSignal, _allow,
)


def agency_pair_access(policy, context_for):
    """Check current SHORTLIST authority before the matcher reads policy or scores a pair."""
    from .policy import Action, AgencyContext, Field, Purpose

    def permit(scope, project, artist):
        context = context_for(scope, project, artist)
        return (
            isinstance(context, AgencyContext) and context.purpose is Purpose.MATCHING
            and (context.tenant_id, context.actor_id, context.project_id, context.subject_id)
            == (scope.tenant_id, scope.principal, project.record_id, artist.record_id)
            and {Field.BRIEF, Field.FIT, Field.PORTFOLIO} <= context.field_scope
            and policy.authorize(scope.principal, context, Action.SHORTLIST).result is Decision.ALLOW
        )

    return permit


def artist_from_card(tenant, card, read_evidence, *, group, proof, styles=(), preferences=(), description=None):
    """Use admitted direct clip credits and structured capability classes from #58."""
    portfolio = card["fields"].get("portfolio", {})

    def pin(ref):
        evidence = read_evidence(ref["evidence_id"], ref["source_revision"])
        if not isinstance(evidence, EvidenceRef) or (evidence.evidence_id, evidence.source_revision) != (
            ref["evidence_id"], ref["source_revision"]
        ):
            raise ContractError("talent card evidence unavailable")
        return evidence

    roles, skills = [], []
    for row in portfolio.get("clips", ()):
        for ref in row["citations"]:
            roles.append(Feature(row["role_id"], Basis.VERIFIED, pin(ref)))
    for row in portfolio.get("capabilities", ()):
        basis = Basis.DECLARED if row["basis"] == "self_declared" else Basis(row["basis"])
        for ref in row["citations"]:
            skills.append(Feature(row["id"], basis, pin(ref)))
    return Artist(Pin(tenant, card["subject_id"], card["profile_revision"], proof), group,
                  tuple(dict.fromkeys(roles)), tuple(dict.fromkeys(skills)), styles, preferences, description)


def project_from_brief(
    tenant, brief, *, kind, proof, styles, requirements, quote_currency, minor_unit_exponent,
    budget_minor, fixed_cost_minor,
    capacity=(), equipment_for=None, description=None,
):
    """Bind #56 role counts and venue territory to trusted cost and capability projections."""
    from .briefs import BriefRevision, Field

    if not isinstance(brief, BriefRevision):
        raise ContractError("matching needs a reviewed project brief revision")
    venue, crew, budget = brief.get(Field.LOCATION), brief.get(Field.CREW), brief.get(Field.BUDGET)
    if venue is None or crew is None or budget is None or budget.currency != quote_currency:
        raise ContractError("matching requires a known project location, roles and same-currency budget")
    if (
        type(minor_unit_exponent) is not int or not 0 <= minor_unit_exponent <= 3
        or type(budget_minor) is not int or not 0 <= budget_minor <= budget.maximum * (10 ** minor_unit_exponent)
    ):
        raise ContractError("proposed budget exceeds the reviewed brief or has no minor-unit scale")
    roles = []
    for line in crew:
        required, preferred = requirements(line.role)
        equipment = equipment_for(line.role) if equipment_for is not None else ()
        roles.extend(Role(f"{line.role}-{index}", line.role, required, preferred, proof, equipment)
                     for index in range(1, line.count + 1))
    return Project(Pin(tenant, brief.project_id, brief.revision, proof), kind, venue.country, tuple(roles),
                   styles, description, quote_currency, budget_minor, fixed_cost_minor, capacity)


def calendar_gate(ledger, principal, plan, evidence):
    """Use the calendar's coarse read-only result for a person or complete team."""
    result = ledger.availability(principal, plan)
    decision = {"available": Decision.ALLOW, "unavailable": Decision.DENY}.get(result, Decision.REVIEW)
    return GateDecision(Gate.AVAILABILITY, decision, evidence)


def local_encoder(encoder, admit_model, *, cancelled=lambda: False):
    """Adapt the reviewed public-text encoder. Private summaries never enter this route."""
    def compare(scope: object, left: Description, right: Description) -> SemanticSignal | None:
        from ..embeddings import Input, Modality

        space = encoder.space
        if any(ref.classification is not Visibility.PUBLIC for ref in left.evidence + right.evidence):
            return None
        if cancelled() or not _allow(admit_model, scope, space):
            return None
        a = encoder.embed(Input(Modality.TEXT, left.text), cancelled=cancelled)
        if a is None or cancelled() or not _allow(admit_model, scope, space):
            return None
        b = encoder.embed(Input(Modality.TEXT, right.text), cancelled=cancelled)
        if b is None or a.space != space or b.space != space or cancelled() or not _allow(admit_model, scope, space):
            return None
        return SemanticSignal(round(a.cosine(b) * 10_000), space.fingerprint, (space.pin.license_review,))
    return compare
