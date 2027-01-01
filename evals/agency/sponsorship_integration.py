"""Rehearse sponsor planning and local review with synthetic campaign evidence."""
from argparse import ArgumentParser
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import json

from test_brand_clearance import Fixture as BrandFixture
from test_brand_prospects import SCOPE as BRAND_SCOPE, proof as brand_proof
from test_sponsor_inventory import NOW, OWNER, catalogue, proof
from test_sponsor_packages import rates
from vjstv.partnerships.brands import Format, Programme
from vjstv.partnerships.clearance import Label, Surface as CreativeSurface, Use, Veto
from vjstv.partnerships.inventory import Access, Campaign, Claim, Inventory, InventoryConflict, Scope
from vjstv.partnerships.package_adapters import brand_clearance, campaign_budget, commercial_contribution
from vjstv.partnerships.packages import PackageKind, Packages, Request, totals
from vjstv.partnerships.planning import plan_campaign


@contextmanager
def planning_fixture():
    sponsor = BrandFixture()
    scope = Scope(BRAND_SCOPE.tenant, BRAND_SCOPE.principal)
    brief = replace(sponsor.request, fit=replace(sponsor.request.fit, format=Format.CHANNEL_UNDERWRITING),
                    additional_formats=(Format.PROMOTED_EVENT,))
    sponsor.advertiser.catalogue = replace(sponsor.advertiser.catalogue, campaigns=(brief,))
    campaign = Campaign(brief.tenant, brief.id, brief.revision, brief.fingerprint, brief.brand_id, "visual-tech",
                        brief.exclusivity_categories)
    stock = catalogue()
    opening = next(item for item in stock.slots if item.id == "opening")
    event = next(item for item in stock.slots if item.id == "event-card")
    project = next(item for item in stock.slots if item.id == "project-card")
    broadcast = replace(
        sponsor.creative, campaign_digest=brief.fingerprint, edition=opening.edition,
        format=Format.CHANNEL_UNDERWRITING, use=Use.UNDERWRITING, channel=stock.policies[0].pool.location,
        disclosure=replace(sponsor.creative.disclosure, label=Label.SPONSORED),
    )
    platform = replace(
        sponsor.creative, campaign_digest=brief.fingerprint, edition=event.edition, rendition="site-rendition",
        format=Format.PROMOTED_EVENT, surface=CreativeSurface.PLATFORM,
        channel=stock.policies[1].pool.location,
        disclosure=replace(sponsor.creative.disclosure, placement=CreativeSurface.PLATFORM),
    )
    creatives = {item.fingerprint: item for item in (broadcast, platform)}
    sponsor.review(approvals=(*sponsor.approvals(broadcast), *sponsor.approvals(platform)))
    channel_policy, site_policy = sponsor.policy(broadcast), sponsor.policy(platform)
    sponsor.rights(replace(channel_policy, renditions=(*channel_policy.renditions, *site_policy.renditions),
                           terms=(*channel_policy.terms, *site_policy.terms)))
    look_up = brand_clearance(sponsor.engine, lambda scoped, digest: creatives.get(digest))
    bank = Inventory(
        authorize=lambda caller, action, _: caller == (OWNER if action is Access.CATALOGUE else scope),
        evidence_current=lambda *_: True, clearance=look_up, clock=lambda: NOW,
    )
    try:
        bank.install(OWNER, stock, proof("operator-inventory"))
        packages = Packages(
            bank, rate_source=lambda *_: rates(), authorize=lambda caller, *_: caller == scope,
            evidence_current=lambda *_: True, campaign_current=campaign_budget(sponsor.advertiser.prospects),
            verify_proposal=lambda _, pin, action, evidence: evidence.evidence_id == "reviewed-package",
            reconcile_economics=commercial_contribution, clock=lambda: NOW,
        )
        request = Request(campaign, "EUR", 9000, (
            Claim(opening.id, opening.revision, 1, broadcast.fingerprint),
            Claim(event.id, event.revision, 1, platform.fingerprint),
            Claim(project.id, project.revision, 1, platform.fingerprint),
        ))
        concepts = (
            Programme("festival-broadcast", "fixture-r1", brief.fit, (brand_proof("festival-broadcast"),)),
            Programme("festival-site-event", "fixture-r1", replace(brief.fit, format=Format.PROMOTED_EVENT),
                      (brand_proof("festival-site-event"),)),
        )
        yield sponsor, packages, scope, request, concepts
    finally:
        bank.close()


def plan():
    with planning_fixture() as (sponsor, packages, scope, request, concepts):
        return plan_campaign(sponsor.advertiser.prospects, packages, scope, request, concepts)


def run():
    with planning_fixture() as (sponsor, packages, scope, request, _):
        comparison = packages.compare(scope, request)
        assert [row.kind for row in comparison.options] == list(PackageKind), comparison.issues
        choice = comparison.options[-1]
        assert ("project-card", "clearance_required") in comparison.issues
        assert packages.client_draft(scope, choice)["flat_fee_minor"] == 8500
        margin = totals(choice.lines)["contribution_minor"]
        assert commercial_contribution(scope, choice, totals(choice.lines)) == margin == 2450
        held = packages.reserve(scope, choice, "approved-review-hold", NOW + timedelta(days=1), proof("reviewed-package"))
        assert len(held["claims"]) == 2

        sponsor.review(vetoes=(Veto("artist-a", NOW, brand_proof("artist-withdrawal", private=True), brand_id="prism"),))
        try:
            packages.client_draft(scope, choice, held_bundle=held["bundle_id"])
        except InventoryConflict:
            pass
        else:
            raise AssertionError("an artist veto left a review draft eligible")
        assert not packages.compare(scope, request).options
        return {"quoted_options": [row.kind.value for row in comparison.options],
                "combined_fee_minor": 8500, "combined_contribution_minor": margin, "currency": "EUR",
                "held_placements": 2, "wrong_placement_blocked": True, "draft_blocked_after_artist_veto": True}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true", help="Export the read-only planning report")
    print(json.dumps(plan() if parser.parse_args().plan else run(), indent=2))
