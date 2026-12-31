"""Reconcile a real pinned package receipt against the pinned scheduler and QoS types."""
from dataclasses import replace
from datetime import timedelta
import json

from test_sponsor_packages import PackageTests, request
from test_sponsor_inventory import BUYER, REVIEWER, NOW, proof
from vjstv.broadcast import AckStatus, ApplyReceipt, PlaybackReport, Schedule, Scheduler, Slot
from vjstv.broadcast_qos import Probe, Receipt
from vjstv.partnerships.delivery import Apply, Outcome, Reconciler, Render, Scope, Witness
from vjstv.partnerships.delivery_adapters import applied_broadcast, layered_access, obligations_from_package, playback_probe
from vjstv.partnerships.packages import PackageAccess, PackageKind
from vjstv.rights import RenditionRights, Rightsholder, RightsAction, RightsLayer, RightsScope, RightsTerm, RightsUse
from vjstv.rights_policy import RightsEngine, RightsPolicy
from vjstv.contracts import Decision


def run():
    fixture = PackageTests()
    fixture.setUp()
    try:
        packages = fixture.service
        option = next(row for row in packages.compare(BUYER, request()).options if row.kind is PackageKind.COMBINED)
        fixture.reviewed.add((BUYER, option.digest, PackageAccess.HOLD, "hold-review"))
        held = packages.reserve(BUYER, option, "delivery-integration", NOW + timedelta(days=1), proof("hold-review"))
        fixture.reviewed.add((REVIEWER, option.digest, PackageAccess.APPROVE, "approved"))
        approved = packages.approve(REVIEWER, option, held["bundle_id"], held["version"], proof("approved"))
        obligations = obligations_from_package(
            option, approved, proof("approved"),
            asset_for=lambda line: f"asset-{line.slot.id}",
            verify_approval=lambda selected, receipt, evidence: receipt ==
            fixture.f.inventory.get(BUYER, selected.request.campaign, "delivery-integration")
            and evidence.evidence_id == "approved",
        )
        channel, website = obligations
        scoped = Scope(channel.binding.tenant, channel.binding.campaign, "sponsor-reviewer")
        scheduler = Scheduler((channel.binding.outlet,), receipt_allowed=lambda _: True)
        slot = Slot(channel.binding.outlet, channel.binding.asset, channel.window.start, channel.window.end,
                    True, channel.binding.placement)
        scheduler.stage(Schedule(channel.binding.schedule_revision, (slot,)))
        assert scheduler.tick(slot.channel, slot.starts_at) == "PROPOSE_APPLY"
        operation = scheduler.channels[slot.channel].pending
        acknowledgment = ApplyReceipt(operation, "channel-applier", True, slot.starts_at)
        try:
            applied_broadcast(channel, acknowledgment, AckStatus.STALE, proof("scheduler"), slot.starts_at,
                              verify_acceptance=lambda *_: True)
        except ValueError:
            pass
        else:
            raise AssertionError("an unaccepted receipt established application")
        status = scheduler.acknowledge(acknowledgment, slot.starts_at)
        accepted = applied_broadcast(channel, acknowledgment, status, proof("scheduler"), slot.starts_at,
                                     verify_acceptance=lambda *_: scheduler.channels[slot.channel].applied == acknowledgment)

        def probe(name, start, end, frames_before, frames_after):
            report = PlaybackReport(operation, "playback-auditor", slot.starts_at + timedelta(seconds=start),
                                    slot.starts_at + timedelta(seconds=end), frames_before, frames_after, True)
            qos = Probe(Receipt(name, operation, "synthetic-player", report.observer_id, report.observed_at), report)
            return playback_probe(channel, qos, channel.creative_digest, proof(name),
                                  verify_creative_window=lambda _, p, identity, ref:
                                  identity == channel.creative_digest and p.receipt.evidence_id == ref.evidence_id)

        playback = (probe("first", 0, 20, 1, 21), probe("second", 10, 30, 11, 31))
        frozen = probe("freeze", 0, 20, 1, 1)
        event_at = website.window.start + timedelta(seconds=1)
        origin = Apply(website.binding, "site-accepted", "site-publisher", website.window.start, website.window.start,
                       proof("site-applied"))
        render = Render(Witness(website.binding, "independent-render", "site-auditor", event_at, proof("page-render")),
                        origin.attempt, "render-token", event_at, website.creative_digest, True)
        before = min(channel.window.start, website.window.start)
        after = max(channel.window.end, website.window.end)
        rights_uses, profiles, terms = {}, [], []
        for item, action in ((channel, RightsAction.BROADCAST), (website, RightsAction.PUBLISH)):
            edition = f"edition-{item.binding.placement}"
            holder = Rightsholder(RightsLayer.CREATOR, f"holder-{item.binding.placement}")
            profile = RenditionRights(edition, f"rendition-{item.binding.placement}", "media-r1", (holder,),
                                      frozenset(set(RightsLayer) - {RightsLayer.CREATOR}), (proof("profile"),))
            profiles.append(profile)
            rights_uses[item.binding.obligation] = tuple(RightsUse(
                RightsScope("owner", *profile.key, item.binding.outlet, purpose, item.creative_digest),
                item.binding.territory, "fixture-bundle",
            ) for purpose in (RightsAction.COMMERCIAL_CAMPAIGN, action))
            terms.extend(RightsTerm(
                holder, use.scope, f"term-{edition}-{use.scope.action}", "term-r1",
                Decision.ALLOW, frozenset({item.binding.territory}), before, after, (proof("usage-rights"),),
            ) for use in rights_uses[item.binding.obligation])
        rights = RightsPolicy(1, "fixture-bundle", tuple(profiles), tuple(terms))
        engine = RightsEngine(lambda: rights, lambda: rights.head, admit_evidence=lambda *_: True,
                              verify_consent_review=lambda *_: False)
        reporter = Reconciler(
            authorize=lambda scope, revision: scope == scoped and revision == 1,
            evidence_current=lambda *_: True,
            accepted_apply=lambda _, item, record: record in (accepted, origin),
            independent=lambda _, item, event: event.witness.observer in {"site-auditor", "playback-auditor"},
            access_windows=layered_access(engine, lambda _, item: (rights_uses[item.binding.obligation], proof("rights"))),
            viewability=lambda *_: False, audience=lambda *_: False,
        )
        normal = reporter.reconcile(scoped, 1, obligations, (accepted, origin), (*playback, render), as_of=after)
        rows = {row.obligation.binding.medium.value: row.to_wire() for row in normal.results}
        assert rows["channel"]["verified_playable_seconds"] == "30"
        assert rows["channel"]["credited"] == "25"
        assert rows["website"]["verified_page_renders"] == 1
        assert rows["website"]["measurable_impressions"] is None
        assert rows["channel"]["measured_unique_people"] is None
        stalled = reporter.reconcile(scoped, 1, (channel,), (accepted,), (frozen,), as_of=after)
        assert stalled.results[0].outcome is Outcome.MISSED
        assert stalled.results[0].verified == 0
        return {"approved_obligations": len(obligations), "verified_playable_seconds": "30",
                "credited_broadcast_seconds": "25", "verified_website_renders": 1,
                "frozen_playback_seconds_credited": "0", "unique_audience_available": False}
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
