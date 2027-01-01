from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import unittest

from test_brand_prospects import Fixture as ProspectsFixture, NOW, SCOPE, brief, proof
from vjstv.contracts import Decision
from vjstv.partnerships.brands import Window, Format
from vjstv.partnerships.clearance import (
    Approval, ClearanceEngine, Code, Creative, Disclosure, DraftRegister, Label, LinkedDraft, LinkedKind,
    ReviewKind, Snapshot, SponsorPlacement, Surface, Use, Veto,
)
from vjstv.rights import (
    ConsentAction, ConsentEvent, RenditionRights, Rightsholder, RightsAction, RightsLayer, RightsTerm,
)
from vjstv.rights_policy import RightsEngine, RightsPolicy


def creative(request):
    return Creative(
        tenant=request.tenant, campaign_id=request.id, campaign_revision=request.revision,
        campaign_digest=request.fingerprint, brand_id=request.brand_id, brand_revision="prism-r1",
        programme="synthetic-facade", programme_revision="fixture-r1", programme_evidence=proof("programme"),
        format=Format.SPONSORED_PERFORMANCE, edition="edition", rendition="rendition", media_revision="media-r1",
        asset_digest="a" * 64, music_digests=("b" * 64,), artists=("artist-a",), likeness=("artist-a",),
        logo_digest="c" * 64, copy_digest="d" * 64, surface=Surface.BROADCAST, channel="channel-1", territory="FR",
        window=request.window, use=Use.PAID_PLACEMENT, agreement_revision="bundle-r1", tags=("projection",),
        disclosure=Disclosure(Label.PAID_PARTNERSHIP, Surface.BROADCAST, "prism", "fr-FR", "e" * 64),
        venue="facade-venue",
    )


class Fixture:
    def __init__(self):
        self.advertiser = ProspectsFixture()
        self.request = brief()
        self.advertiser.catalogue = replace(self.advertiser.catalogue, campaigns=(self.request,))
        self.creative = creative(self.request)
        self.now = NOW
        self.allowed_reviewers = {
            ReviewKind.ASSET: "asset-auditor", ReviewKind.INVENTORY: "inventory-reviewer",
            ReviewKind.EDITORIAL: "editor", ReviewKind.RIGHTS: "rights-reviewer", ReviewKind.VENUE: "venue-reviewer",
            ReviewKind.ASSOCIATION: "artist-a", ReviewKind.LIKENESS: "artist-a", ReviewKind.CAMPAIGN: "brand-approver",
        }
        self.review_state = Snapshot(SCOPE.tenant, 1, self.approvals(self.creative), (), ())
        self.review_head = self.review_state.head
        self.rights_state = self.policy(self.creative)
        self.rights_head = self.rights_state.head
        self.engine = ClearanceEngine(
            self.advertiser.prospects,
            RightsEngine(lambda: self.rights_state, lambda: self.rights_head, admit_evidence=lambda *_: True,
                         verify_consent_review=lambda *_: False),
            authorize=lambda scope, _: scope == SCOPE,
            snapshot=lambda _: self.review_state, current_head=lambda _: self.review_head,
            verify_reviewer=lambda _, approval, __: approval.reviewer == self.allowed_reviewers.get(approval.kind),
            clock=lambda: self.now,
        )

    def approvals(self, item):
        subjects = {
            ReviewKind.ASSET: item.asset_digest, ReviewKind.INVENTORY: item.channel,
            ReviewKind.EDITORIAL: item.programme, ReviewKind.RIGHTS: item.asset_digest, ReviewKind.VENUE: item.venue,
            ReviewKind.ASSOCIATION: "artist-a", ReviewKind.LIKENESS: "artist-a", ReviewKind.CAMPAIGN: "brand-approver",
        }
        return tuple(Approval(item.fingerprint, kind, subject, self.allowed_reviewers[kind],
                              Decision.ALLOW, NOW - timedelta(hours=1), item.window.ends_at + timedelta(days=1),
                              (proof(f"private-{kind.value}", private=True),))
                     for kind, subject in subjects.items() if subject is not None)

    def policy(self, item, *, actions=None, no_music=False):
        holders = tuple(Rightsholder(layer, f"rights-{layer.value}") for layer in RightsLayer
                        if not no_music or layer is not RightsLayer.MUSIC)
        profile = RenditionRights(item.edition, item.rendition, item.media_revision, holders,
                                  frozenset({RightsLayer.MUSIC}) if no_music else frozenset(), (proof("asset-profile"),))
        uses = item.rights_uses() if actions is None else actions
        terms = tuple(RightsTerm(
            holder, use.scope, f"{holder.holder_id}-{use.scope.action.value}", "term-r1",
            Decision.ALLOW, frozenset({use.territory}), item.window.starts_at, item.window.ends_at,
            (proof(f"{holder.holder_id}-{use.scope.action.value}"),),
        ) for holder in holders for use in uses)
        return RightsPolicy(1, item.agreement_revision, (profile,), terms)

    def review(self, **changes):
        self.review_state = replace(self.review_state, generation=self.review_state.generation + 1, **changes)
        self.review_head = self.review_state.head

    def rights(self, policy):
        self.rights_state = replace(policy, generation=self.rights_state.generation + 1)
        self.rights_head = self.rights_state.head

    def evaluate(self, item=None):
        return self.engine.evaluate(SCOPE, item if item is not None else self.creative)


class ClearanceTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()

    def test_extra_campaign_format_requires_its_own_surface_and_current_campaign_revision(self):
        f = self.f
        request = replace(f.request, additional_formats=(Format.VENUE_PARTNERSHIP,))
        f.advertiser.catalogue = replace(f.advertiser.catalogue, campaigns=(request,))
        self.assertEqual(f.evaluate().code, Code.SCOPE)
        venue = replace(f.creative, campaign_digest=request.fingerprint, format=Format.VENUE_PARTNERSHIP,
                        surface=Surface.VENUE, channel="facade-venue",
                        disclosure=replace(f.creative.disclosure, placement=Surface.VENUE))
        f.review(approvals=f.approvals(venue))
        f.rights(f.policy(venue))
        self.assertEqual(f.evaluate(venue).result, Decision.ALLOW)
        self.assertEqual(f.evaluate(replace(venue, surface=Surface.BROADCAST)).code, Code.SCOPE)
        self.assertEqual(f.evaluate(replace(venue, format=Format.PROMOTED_EVENT)).code, Code.SCOPE)
        revised = replace(request, revision=2, additional_formats=())
        f.advertiser.catalogue = replace(f.advertiser.catalogue, campaigns=(request, revised))
        self.assertEqual(f.evaluate(venue).code, Code.CAMPAIGN)

    def test_allowed_review_is_cited_and_draft_excludes_private_data(self):
        receipt = self.f.evaluate()
        self.assertEqual(receipt.result, Decision.ALLOW)
        self.assertEqual(receipt.creative_digest, self.f.creative.fingerprint)
        self.assertEqual(receipt.expires_at, self.f.request.respond_by)
        body = DraftRegister(self.f.engine).link(SCOPE, "local-draft", LinkedKind.PROPOSAL, self.f.creative)
        self.assertEqual(body["status"], "draft_for_human_review")
        self.assertEqual(body["disclosure_label"], "paid_partnership")
        self.assertEqual({row["evidence_id"] for row in body["citations"]}, {"prism-identity", "programme"})
        rendered = json.dumps(body)
        for private in ("artist-a", "brand-approver", "budget", "private-intake", "private-likeness", "reach"):
            self.assertNotIn(private, rendered)

    def test_edited_replay_requires_edit_and_embed_only_denies_sponsorship(self):
        f = self.f
        item = replace(f.creative, use=Use.REPLAY, edited=True)
        f.review(approvals=f.approvals(item))
        f.rights(f.policy(item, actions=tuple(use for use in item.rights_uses() if use.scope.action is not RightsAction.EDIT)))
        self.assertEqual((f.evaluate(item).result, f.evaluate(item).code), (Decision.DENY, Code.RIGHTS))
        f.rights(f.policy(item, actions=(replace(item.rights_uses()[0],
                                                scope=replace(item.rights_uses()[0].scope, action=RightsAction.EMBED)),)))
        self.assertEqual(f.evaluate(item).code, Code.RIGHTS)
        f.rights(f.policy(item))
        self.assertEqual(f.evaluate(item).result, Decision.ALLOW)

    def test_exact_brand_creative_copy_territory_revision_and_replay_window(self):
        f = self.f
        for changes in ({"logo_digest": "9" * 64}, {"copy_digest":"8" * 64}, {"asset_digest": "7" * 64},
                        {"use": Use.REPLAY}, {"window": Window(f.creative.window.starts_at,
                                                               f.creative.window.ends_at - timedelta(hours=1))}):
            with self.subTest(changes=changes):
                self.assertEqual(f.evaluate(replace(f.creative, **changes)).code, Code.APPROVAL)
        for changes in ({"territory": "GB"}, {"brand_id": "spectrum"}, {"campaign_digest": "0" * 64}):
            with self.subTest(changes=changes):
                self.assertEqual(f.evaluate(replace(f.creative, **changes)).code, Code.SCOPE)
        self.assertEqual(f.evaluate(replace(f.creative, disclosure=None)).code, Code.DISCLOSURE)
        self.assertEqual(f.evaluate(replace(f.creative, disclosure=replace(f.creative.disclosure, label=Label.FUNDED_BY),
                                            use=Use.ENDORSEMENT)).code, Code.DISCLOSURE)
        f.advertiser.catalogue = replace(f.advertiser.catalogue, campaigns=(f.request, replace(f.request, revision=2)))
        self.assertEqual(f.evaluate().code, Code.CAMPAIGN)

    def test_competing_siblings_exclusivity_and_other_territory(self):
        f = self.f
        occupied = SponsorPlacement("spectrum", "visual-tech", f.creative.channel, "FR", f.creative.window,
                                    True, 60, (), proof("other-sponsor"))
        f.review(placements=(occupied,))
        self.assertEqual((f.evaluate().result, f.evaluate().code), (Decision.DENY, Code.CONFLICT))
        f.review(placements=(replace(occupied, territory="GB"),))
        self.assertEqual(f.evaluate().result, Decision.ALLOW)
        adjacent = Window(f.creative.window.ends_at + timedelta(minutes=10), f.creative.window.ends_at + timedelta(hours=2))
        f.review(placements=(replace(occupied, category="other-category", window=adjacent, exclusive=False,
                                     competing_brands=("prism",)),))
        self.assertEqual(f.evaluate().code, Code.CONFLICT)
        f.review(placements=(replace(occupied, window=adjacent, adjacent_minutes=0),))
        self.assertEqual(f.evaluate().result, Decision.ALLOW)

    def test_independent_reviews_venue_denial_and_incomplete_rights_window(self):
        f = self.f
        f.allowed_reviewers[ReviewKind.RIGHTS] = f.allowed_reviewers[ReviewKind.EDITORIAL]
        f.review(approvals=f.approvals(f.creative))
        self.assertEqual(f.evaluate().code, Code.APPROVAL)
        f.allowed_reviewers[ReviewKind.RIGHTS] = "rights-reviewer"
        approved = f.approvals(f.creative)
        f.review(approvals=tuple(replace(row, decision=Decision.DENY) if row.kind is ReviewKind.VENUE else row
                                 for row in approved))
        self.assertEqual((f.evaluate().result, f.evaluate().code), (Decision.DENY, Code.DECLINED))
        f.review(approvals=approved)
        f.rights(f.policy(f.creative, no_music=True))
        self.assertEqual(f.evaluate().code, Code.MUSIC)
        policy = f.policy(f.creative)
        f.rights(replace(policy, terms=tuple(replace(term, expires_at=f.creative.window.ends_at - timedelta(hours=1))
                                             for term in policy.terms)))
        self.assertEqual(f.evaluate().code, Code.WINDOW)

    def test_artist_veto_invalidates_proposals_staging_and_restore_without_disclosure(self):
        f = self.f
        registry = DraftRegister(f.engine)
        allowed = f.evaluate()
        original_snapshot = Snapshot.parse(json.loads(json.dumps(f.review_state.to_wire())))
        original_link = LinkedDraft("offer", LinkedKind.PROPOSAL, f.creative, allowed)
        restored_link = LinkedDraft.parse(json.loads(json.dumps(original_link.to_wire())))
        self.assertEqual(restored_link, original_link)
        self.assertTrue(DraftRegister(f.engine).restore(SCOPE, restored_link))
        for key, kind in (("offer", LinkedKind.PROPOSAL), ("parked", LinkedKind.STAGED_ITEM)):
            self.assertEqual(registry.link(SCOPE, key, kind, f.creative)["status"], "draft_for_human_review")
        veto = Veto("artist-a", NOW, proof("artist-private-veto", private=True), brand_id="prism")
        f.review(vetoes=(veto,))
        self.assertEqual(f.evaluate().code, Code.VETO)
        response = registry.reopen(SCOPE, "offer")
        self.assertEqual(response, {"schema_version": "1", "status": "blocked", "next_human_action": "review_unbranded_alternative"})
        self.assertEqual(registry.invalidate(SCOPE), ("offer", "parked"))
        self.assertFalse(DraftRegister(f.engine).restore(SCOPE, restored_link))
        f.review_state = original_snapshot
        self.assertEqual(f.evaluate().code, Code.UNAVAILABLE)
        self.assertFalse(registry.restore(SCOPE, LinkedDraft("parked", LinkedKind.STAGED_ITEM, f.creative, allowed)))

    def test_asset_rights_cannot_substitute_artist_likeness_or_public_programme_evidence(self):
        f = self.f
        f.review(approvals=tuple(row for row in f.review_state.approvals if row.kind is not ReviewKind.LIKENESS))
        self.assertEqual(f.evaluate().code, Code.APPROVAL)
        f.review(approvals=f.approvals(f.creative))
        allowed = f.evaluate()
        self.assertEqual(allowed.result, Decision.ALLOW)
        f.advertiser.withdrawn.add("programme")
        self.assertEqual(f.evaluate().code, Code.UNAVAILABLE)
        self.assertFalse(DraftRegister(f.engine).restore(
            SCOPE, LinkedDraft("saved", LinkedKind.PROPOSAL, f.creative, allowed)
        ))

    def test_shared_layer_withdrawal_and_new_rights_head_invalidate_cached_drafts(self):
        f = self.f
        registry = DraftRegister(f.engine)
        registry.link(SCOPE, "offer", LinkedKind.PROPOSAL, f.creative)
        policy = f.policy(f.creative)
        holder = next(item for item in policy.renditions[0].holders if item.layer is RightsLayer.MUSIC)
        withdrawal = ConsentEvent(holder, 1, ConsentAction.WITHDRAW, NOW, "holder", (proof("rights-withdrawal"),))
        f.rights(replace(policy, consent=(withdrawal,)))
        self.assertEqual(f.evaluate().code, Code.RIGHTS)
        self.assertEqual(registry.reopen(SCOPE, "offer")["status"], "blocked")

    def test_clearance_fixture_replay(self):
        path = Path(__file__).with_name("fixtures") / "partnerships" / "clearance-cases.v1.json"
        cases = json.loads(path.read_text())
        self.assertEqual(cases["schema_version"], "1")
        for row in cases["cases"]:
            with self.subTest(case=row["id"]):
                f = Fixture()
                item = Creative.parse(cases["creative"])
                if row["mutation"] == "no_disclosure":
                    item = replace(item, disclosure=None)
                elif row["mutation"] == "edited":
                    item = replace(item, use=Use.EDITED_EXCERPT)
                elif row["mutation"] == "veto":
                    f.review(vetoes=(Veto("artist-a", NOW, proof("veto", private=True)),))
                elif row["mutation"] == "lost_approval":
                    f.review(approvals=f.review_state.approvals[:-1])
                self.assertEqual(f.evaluate(item).code, row["expected"])
