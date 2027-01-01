from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from evals.agency.sponsorship_integration import planning_fixture
from test_brand_prospects import proof as brand_proof
from test_sponsor_inventory import NOW, OWNER, catalogue, proof
from test_sponsor_packages import rates
from vjstv.partnerships.clearance import SponsorPlacement, Veto
from vjstv.partnerships.inventory import InventoryDenied
from vjstv.partnerships.packages import Option, PackageAccess
from vjstv.partnerships.planning import plan_campaign


class AdvertisingPlanTests(unittest.TestCase):
    def test_planner_builds_three_cited_drafts_without_allocation_or_audience_promises(self):
        with planning_fixture() as (sponsor, service, scope, request, concepts):
            with patch.object(service.inventory, "reserve", side_effect=AssertionError("unexpected hold")), \
                    patch.object(service.inventory, "change", side_effect=AssertionError("unexpected write")):
                report = plan_campaign(sponsor.advertiser.prospects, service, scope, request, concepts)
        self.assertEqual(report["campaign"]["formats"], ["channel_underwriting", "promoted_event"])
        self.assertEqual(len(report["concepts"]["suggestions"]), 2)
        self.assertTrue(report["campaign"]["citations"])
        self.assertEqual(report["next_human_action"], "review_exact_proposal")
        drafts = report["client_drafts"]
        self.assertEqual([row["draft"]["package"] for row in drafts], ["channel_only", "platform_only", "combined"])
        combined = report["comparison"]["options"][-1]
        self.assertEqual(combined["economics"]["talent_minor"], 1200)
        self.assertEqual(combined["economics"]["sales_commission_minor"], 850)
        self.assertEqual(combined["economics"]["contribution_minor"], 2450)
        self.assertEqual(Option.parse(combined["option"]).digest, drafts[-1]["proposal_digest"])
        self.assertEqual([line["disclosure"] for line in drafts[-1]["draft"]["deliverables"]],
                         ["paid_partnership", "sponsored"])
        for row in drafts:
            self.assertEqual(row["draft"]["historical_measurements"], [])
        self.assertFalse(any(key in json.dumps(drafts)
                             for key in ("budget", "commission", "margin", "private-intake", "impressions")))

    def test_unavailable_inventory_and_negative_margin_are_reported_separately(self):
        with planning_fixture() as (sponsor, service, scope, request, concepts):
            stock = catalogue()
            channel, site = stock.policies
            service.inventory.install(OWNER, replace(stock, generation=2, policies=(
                channel, replace(site, excluded_categories=("visual-tech",))
            )), proof("owner-category-review"))
            service.rate_source = lambda *_: tuple(replace(row, production_minor=20_000)
                                                   if row.slot == "opening" else row for row in rates())
            report = plan_campaign(sponsor.advertiser.prospects, service, scope, request, concepts)
        self.assertEqual(report["client_drafts"], [])
        self.assertEqual(report["next_human_action"], "resolve_campaign_issues")
        self.assertIn({"candidate": "event-card", "reason": "sponsor_category_restricted"},
                      report["comparison"]["issues"])
        self.assertIn({"candidate": "opening", "reason": "negative_placement_margin"},
                      report["comparison"]["issues"])

    def test_competing_sponsor_withdrawn_consent_and_client_draft_access(self):
        with planning_fixture() as (sponsor, service, scope, request, concepts):
            creative = sponsor.creative
            sponsor.review(placements=(SponsorPlacement(
                "competing-brand", "visual-tech", "channel-1", "FR",
                creative.window, True, 0, (), brand_proof("competing-placement"),
            ),))
            report = plan_campaign(sponsor.advertiser.prospects, service, scope, request, concepts)
            self.assertEqual([row["draft"]["package"] for row in report["client_drafts"]], ["platform_only"])
            sponsor.review(vetoes=(Veto("artist-a", NOW, brand_proof("consent-withdrawal", private=True),
                                          brand_id="prism"),))
            self.assertEqual(plan_campaign(sponsor.advertiser.prospects, service, scope, request)["client_drafts"], [])
            sponsor.review(vetoes=(), placements=())
            service.authorize = lambda _, campaign, action: action is PackageAccess.COMPARE
            with self.assertRaises(InventoryDenied):
                plan_campaign(sponsor.advertiser.prospects, service, scope, request)

    def test_rate_revision_during_draft_handoff_requires_a_new_quote(self):
        with planning_fixture() as (sponsor, service, scope, request, concepts):
            original_draft = service.client_draft

            def reprice(scope, option):
                service.rate_source = lambda *_: tuple(replace(row, revision=2) for row in rates())
                return original_draft(scope, option)

            with patch.object(service, "client_draft", side_effect=reprice):
                report = plan_campaign(sponsor.advertiser.prospects, service, scope, request, concepts)
        self.assertEqual(report["comparison"]["options"], [])
        self.assertEqual(report["client_drafts"], [])
        self.assertEqual({row["candidate"] for row in report["comparison"]["issues"]
                          if row["reason"] == "proposal_needs_revalidation"},
                         {"channel_only", "platform_only", "combined"})
