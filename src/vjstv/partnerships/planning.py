"""Read-only handoff from reviewed campaign intake to a manager's sponsorship comparison."""

from .inventory import InventoryConflict, InventoryDenied, Scope, citations
from .package_adapters import _campaign
from .packages import Comparison, PackageAccess, Request


def plan_campaign(prospects, packages, scope: Scope, request: Request, programmes=()):
    """Return private option assumptions and the independently authorized client drafts."""
    packages._authorize(scope, request, PackageAccess.COMPARE)
    verified = _campaign(prospects, scope, request.campaign)
    if verified is None:
        raise InventoryDenied()
    scoped, brief, brand = verified
    concepts = prospects.programming(scoped, brief.id, brief.revision, programmes)
    comparison = packages.compare(scope, request)
    issues, options, drafts = list(comparison.issues), [], []
    for option in comparison.options:
        try:
            draft = packages.client_draft(scope, option)
        except InventoryConflict:
            issues.append((option.kind.value, "proposal_needs_revalidation"))
        else:
            options.append(option)
            drafts.append({"proposal_digest": option.digest, "draft": draft})
    packages._authorize(scope, request, PackageAccess.COMPARE)
    if _campaign(prospects, scope, request.campaign) != verified:
        raise InventoryDenied()
    return {
        "schema_version": "1",
        "kind": "advertising_plan_for_human_review",
        "campaign": {
            "id": brief.id, "revision": brief.revision, "digest": brief.fingerprint, "brand_id": brand.id,
            "objective": brief.fit.objective.value, "territory": brief.fit.territory,
            "formats": sorted(brief.formats), "currency": request.currency,
            "reviewed_budget_minor": brief.budget_minor, "planning_cap_minor": request.budget_minor,
            "citations": citations((brief.intake, *brand.evidence)),
        },
        "pricing_assumptions": {
            "basis": "flat_fee_per_placement_unit", "commission": "round_half_up_per_line",
            "audience_basis": "independently_verified_historical_measurements_only",
        },
        "concepts": concepts,
        "comparison": Comparison(tuple(options), tuple(issues)).to_wire(),
        "client_drafts": drafts,
        "next_human_action": "review_exact_proposal" if drafts else "resolve_campaign_issues",
    }
