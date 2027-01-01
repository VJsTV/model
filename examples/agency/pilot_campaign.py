"""Bind a synthetic sponsor's reviewed creative to the archived pilot project."""

from dataclasses import replace
from datetime import timedelta

from test_brand_clearance import Fixture as BrandFixture, proof as brand_proof
from test_brand_prospects import SCOPE as BRAND_SCOPE
from test_sponsor_inventory import NOW, OWNER, catalogue, proof
from test_sponsor_packages import rates
from vjstv.broadcast import ApplyReceipt, PlaybackReport, Schedule, Scheduler, Slot
from vjstv.contracts import Decision
from vjstv.partnerships.clearance import Label, Surface as CreativeSurface, Veto
from vjstv.partnerships.delivery import AccessWindow, Apply, Outcome, Reconciler, Render, Scope as DeliveryScope, Witness
from vjstv.partnerships.delivery_adapters import applied_broadcast, obligations_from_package, playback_observation
from vjstv.partnerships.inventory import Access, Campaign, Claim, Inventory, InventoryConflict, Scope
from vjstv.partnerships.package_adapters import brand_clearance, campaign_budget, commercial_contribution
from vjstv.partnerships.packages import PackageAccess, PackageKind, Packages, Request, totals


def observe(option, approved, inventory, buyer, sponsor, creatives, partial):
    approval = proof("approved")
    obligations = obligations_from_package(
        option, approved, approval, asset_for=lambda line: line.slot.edition,
        verify_approval=lambda selected, record, evidence: (
            record == inventory.get(buyer, selected.request.campaign, "pilot-campaign") and evidence == approval),
    )
    channel, website = obligations
    scope = DeliveryScope(channel.binding.tenant, channel.binding.campaign, "independent-delivery-reviewer")
    scheduler = Scheduler((channel.binding.outlet,), receipt_allowed=lambda _: True)
    slot = Slot(channel.binding.outlet, channel.binding.asset, channel.window.start, channel.window.end,
                True, channel.binding.placement)
    scheduler.stage(Schedule(channel.binding.schedule_revision, (slot,)))
    scheduler.tick(slot.channel, slot.starts_at)
    operation = scheduler.channels[slot.channel].pending
    receipt = ApplyReceipt(operation, "synthetic-publisher", True, slot.starts_at)
    applied = applied_broadcast(channel, receipt, scheduler.acknowledge(receipt, slot.starts_at),
                                proof("applied-schedule"), slot.starts_at,
                                verify_acceptance=lambda *_: scheduler.channels[slot.channel].applied == receipt)

    def witness_playback(key, start, end, frame_start, frame_end):
        observed = PlaybackReport(operation, "independent-player", slot.starts_at + timedelta(seconds=start),
                                  slot.starts_at + timedelta(seconds=end), frame_start, frame_end, True)
        return playback_observation(
            channel, observed, channel.creative_digest, proof(key), observed.observed_at,
            verify_observation=lambda item, submitted, identity, ref, received: (
                submitted == observed and identity == item.creative_digest and identity in creatives
                and ref == proof(key) and received == observed.observed_at and submitted.observer_id != receipt.applier_id
            ),
        )

    observations = (witness_playback("verified-first-half", 0, 15, 0, 15),
                    witness_playback("second-half", 15, 30, 15, 15 if partial else 30))
    start = website.window.start
    seen = start + timedelta(seconds=1)
    site = Apply(website.binding, "site-applied", "site-renderer", start, start, proof("site-applied"))
    render = Render(Witness(website.binding, "site-observation", "independent-site-auditor", seen, proof("site-render")),
                    site.attempt, "synthetic-render-token", seen, website.creative_digest, True)

    def access(_, item):
        creative = creatives[item.creative_digest]
        clearance = sponsor.evaluate(creative)
        return (AccessWindow(item.binding, item.creative_digest, (item.window,), proof("audited-rights-window"))
                if clearance.result is Decision.ALLOW and
                creative.window.starts_at <= item.window.start < item.window.end <= creative.window.ends_at else None)

    reconciler = Reconciler(authorize=lambda requested, revision: requested == scope and revision == 1,
                            evidence_current=lambda _, ref: ref.reviewed,
                            accepted_apply=lambda _, item, record: record in (applied, site),
                            independent=lambda _, item, event: event.witness.observer in {
                                "independent-player", "independent-site-auditor"},
                            access_windows=access, viewability=lambda *_: False, audience=lambda *_: False)
    report = reconciler.reconcile(scope, 1, obligations, (applied, site), (*observations, render),
                                  as_of=max(item.window.end for item in obligations))
    channel_result = next(row for row in report.results if row.obligation == channel)
    expected = Outcome.MISSED if partial else Outcome.DELIVERED
    if channel_result.outcome is not expected:
        raise AssertionError(f"unexpected independent playback outcome {channel_result.outcome}")
    outward = reconciler.sponsor_report(
        scope, 1, "fixture-sponsor", obligations, (applied, site), (*observations, render),
        as_of=report.as_of, authorize_recipient=lambda caller, revision, recipient: (
            caller == scope and revision == option.request.campaign.revision and recipient == "fixture-sponsor"
            and all(sponsor.evaluate(creative).result is Decision.ALLOW for creative in creatives.values())
        ),
    )
    return report.to_wire(), outward


def run(project, variant, execute_project):
    sponsor = BrandFixture()
    buyer = Scope(BRAND_SCOPE.tenant, BRAND_SCOPE.principal)
    reviewer = Scope(BRAND_SCOPE.tenant, "independent-package-reviewer")
    brief = sponsor.request
    prospect = sponsor.advertiser.prospects.rank(BRAND_SCOPE, brief.fit)
    if not prospect["prospects"] or prospect["prospects"][0]["intent"] != "verified_inbound":
        raise AssertionError("current reviewed sponsor brief unavailable")
    campaign = Campaign(brief.tenant, brief.id, brief.revision, brief.fingerprint, brief.brand_id, "visual-tech",
                        brief.exclusivity_categories)
    stock = catalogue()
    opening = next(item for item in stock.slots if item.id == "opening")
    site = next(item for item in stock.slots if item.id == "project-card")
    programme = replace(sponsor.creative, programme=project["project_id"],
                        programme_revision=project["project_brief"]["revision"],
                        programme_evidence=replace(brand_proof("released-fixture-programme"),
                                                   source_revision=project["project_brief"]["revision"]),
                        music_digests=(),
                        artists=(project["artist_id"],), likeness=(project["artist_id"],))
    broadcast = replace(programme, edition=opening.edition, channel=stock.policies[0].pool.location,
                        disclosure=replace(programme.disclosure, label=Label.SPONSORED))
    platform = replace(programme, edition=site.edition, rendition="site-rendition", surface=CreativeSurface.PLATFORM,
                       channel=stock.policies[1].pool.location,
                       disclosure=replace(programme.disclosure, placement=CreativeSurface.PLATFORM))
    creatives = {item.fingerprint: item for item in (broadcast, platform)}
    sponsor.review(approvals=(*sponsor.approvals(broadcast), *sponsor.approvals(platform)))
    broadcast_policy, platform_policy = sponsor.policy(broadcast, no_music=True), sponsor.policy(platform, no_music=True)
    sponsor.rights(replace(broadcast_policy, renditions=(*broadcast_policy.renditions, *platform_policy.renditions),
                           terms=(*broadcast_policy.terms, *platform_policy.terms)))
    clearance = brand_clearance(sponsor.engine, lambda scoped, digest: creatives.get(digest))
    bank = Inventory(authorize=lambda who, action, _: (
                         who == OWNER if action is Access.CATALOGUE else
                         who == reviewer if action is Access.APPROVE else
                         who in {buyer, reviewer} if action is Access.READ else who == buyer),
                     evidence_current=lambda _, ref: ref.reviewed, clearance=lambda _, *args: clearance(buyer, *args),
                     verify_review=lambda who, _, __, ___, ____, ref: who == reviewer and ref == proof("approved"),
                     clock=lambda: NOW)
    try:
        bank.install(OWNER, stock, proof("inventory-review"))
        packages = Packages(bank, rate_source=lambda *_: rates(), authorize=lambda who, *_: who in {buyer, reviewer},
                            evidence_current=lambda _, ref: ref.reviewed,
                            campaign_current=lambda _, requested: campaign_budget(sponsor.advertiser.prospects)(buyer, requested),
                            verify_proposal=lambda who, _, action, ref: (who, action, ref.evidence_id) in {
                                (buyer, PackageAccess.HOLD, "hold-review"), (reviewer, PackageAccess.APPROVE, "approved")},
                            reconcile_economics=commercial_contribution, clock=lambda: NOW)
        request = Request(campaign, "EUR", 9000, tuple(Claim(slot.id, slot.revision, 1, creative.fingerprint)
                                                      for slot, creative in ((opening, broadcast), (site, platform))))
        comparison = packages.compare(buyer, request)
        option = next((row for row in comparison.options if row.kind is PackageKind.COMBINED), None)
        if option is None:
            raise AssertionError((comparison.issues, [sponsor.evaluate(creative).code for creative in creatives.values()]))
        public_draft = packages.client_draft(buyer, option)
        held = packages.reserve(buyer, option, "pilot-campaign", NOW + timedelta(days=1), proof("hold-review"))
        approved = packages.approve(reviewer, option, held["bundle_id"], held["version"], proof("approved"))
        output = {"project_id": project["project_id"], "campaign_id": campaign.id, "offer": public_draft,
                  "prospect": prospect,
                  "clearance": [sponsor.evaluate(creative).to_wire() for creative in creatives.values()],
                  "options": [row.kind.value for row in comparison.options],
                  "approved": approved, "estimate": totals(option.lines)}
        if variant == "revoked_consent":
            sponsor.review(vetoes=(Veto(project["artist_id"], NOW, brand_proof("artist-veto", private=True),
                                        brand_id=brief.brand_id),))
            try:
                packages.client_draft(buyer, option, held_bundle=held["bundle_id"])
            except InventoryConflict:
                return execute_project(), output | {
                    "status": "withheld", "reason": "consent_revoked",
                    "after_veto": [sponsor.evaluate(creative).to_wire() for creative in creatives.values()],
                }
            raise AssertionError("an artist veto retained the approved package")
        completed_project = execute_project()
        result, sponsor_summary = observe(option, approved, bank, buyer, sponsor, creatives, variant == "partial_broadcast")
        return completed_project, output | {"status": "reconciled_simulation", "delivery": result,
                                            "sponsor_summary": sponsor_summary}
    finally:
        bank.close()
