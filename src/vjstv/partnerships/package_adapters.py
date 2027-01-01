"""Read-only integration with campaign clearance and exact commercial scenarios."""
from datetime import timedelta

from ..contracts import ContractError, Decision
from .inventory import ClearancePin, Placement, Surface, fingerprint


def _campaign(prospects, scope, campaign):
    from .brands import Scope

    scoped = Scope(scope.tenant, scope.actor)
    verified = prospects.campaign(scoped, campaign.id, campaign.revision)
    if verified is not None:
        brief, brand = verified
        if ((brief.tenant, brief.fingerprint, brand.id, brand.category)
                == (campaign.tenant, campaign.digest, campaign.brand, campaign.category)
                and frozenset(brief.exclusivity_categories) == frozenset(campaign.exclusivity)):
            return scoped, brief, brand
    return None


def campaign_budget(prospects):
    """Constrain a price comparison to the current reviewed campaign budget."""
    def current(scope, request):
        verified = _campaign(prospects, scope, request.campaign)
        if verified is None:
            return False
        _, brief, _ = verified
        if brief.budget_minor is None:
            return request.budget_minor is None and (brief.currency is None or request.currency == brief.currency)
        return (request.currency == brief.currency and request.budget_minor is not None
                and request.budget_minor <= brief.budget_minor)
    return current


def brand_clearance(engine, read_creative):
    """Pin the exact Session 26 clearance to the placement's edition, surface and campaign."""
    from .brands import Format
    from .clearance import Creative, Surface as CreativeSurface

    compatible = {
        Format.PROMOTED_EVENT: (Placement.EVENT_PROMOTION,),
        Format.FESTIVAL_PARTNERSHIP: (Placement.FESTIVAL_COVERAGE, Placement.EVENT_PROMOTION),
    }

    def clearance(scope, campaign, claim, slot, policy):
        verified = _campaign(engine.prospects, scope, campaign)
        if verified is None:
            return None
        scoped, brief, brand = verified
        item = read_creative(scoped, claim.creative_digest)
        if not isinstance(item, Creative) or item.fingerprint != claim.creative_digest or item.disclosure is None:
            return None
        if item.format in compatible and slot.placement not in compatible[item.format]:
            return None
        surface = CreativeSurface.BROADCAST if policy.pool.surface is Surface.CHANNEL else CreativeSurface.PLATFORM
        if ((item.tenant, item.campaign_id, item.campaign_revision, item.campaign_digest, item.brand_id, item.brand_revision)
                != (brief.tenant, brief.id, brief.revision, brief.fingerprint, brand.id, brand.revision)
                or item.edition != slot.edition or item.surface is not surface or item.channel != policy.pool.location
                or item.territory != policy.pool.territory or item.disclosure.label.value != slot.disclosure
                or not item.window.covers(slot.window)):
            return None
        evaluated = engine.evaluate(scoped, item)
        if evaluated.result is Decision.ALLOW and evaluated.creative_digest == claim.creative_digest:
            return ClearancePin(fingerprint(evaluated.to_wire()), evaluated.expires_at)
        return None
    return clearance


def commercial_contribution(scope, option, local):
    """Reconcile a single quoted package with the Session 21 principal cost engine."""
    from ..commercial.scenario import (
        BPS, CURRENCIES, INPUTS, Delivery, Estimate, Offer, Recognition, Rights, Scenario, Source, SourceKind,
        SponsorConflict, evaluate,
    )

    if option.request.currency not in CURRENCIES:
        raise ContractError("currency unavailable in the commercial scenario engine")
    date = option.priced_at.date()
    facts = dict.fromkeys(INPUTS, 0)
    # One specified package is priced once. These coordinates do not model market
    # volume or conversion and are absent from client output.
    facts.update(opportunities=1, conversion_bps=BPS, price_minor=local["price_minor"],
                 delivery_bps=BPS, work_incurred_bps=BPS, creator_fixed_minor=local["talent_minor"],
                 rights_fixed_minor=local["rights_minor"],
                 production_fixed_minor=local["production_minor"] + local["opportunity_minor"],
                 support_fixed_minor=local["sales_commission_minor"])
    assumption_sources = {
        row.slot.id: Source(SourceKind.REVIEWED, row.rate.evidence.evidence_id, row.rate.evidence.source_revision, date)
        for row in option.lines
    }
    source_id = "composed-package"
    assumption_sources[source_id] = Source(SourceKind.REVIEWED, option.digest, str(option.generation), date)
    horizon = max(row.slot.window.ends_at.date() for row in option.lines)
    if horizon <= date:
        horizon = date + timedelta(days=1)
    scenario = Scenario(option.request.campaign.id, Offer.SPONSORED_BROADCAST, Recognition.PRINCIPAL,
                        Delivery.PLANNED, Rights.CLEARED_FOR_SCENARIO, SponsorConflict.REVIEWED_CLEAR,
                        option.request.currency, date, date, horizon, "single-package",
                        assumption_sources, {key: Estimate(value, source_id) for key, value in facts.items()})
    return evaluate(scenario)["contribution_minor"]
