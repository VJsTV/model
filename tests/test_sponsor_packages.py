from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import unittest

from test_sponsor_inventory import BUYER, NOW, OWNER, REVIEWER, WEEK, Fixture, campaign, catalogue, claim, proof
from vjstv.contracts import Visibility
from vjstv.partnerships.inventory import Access, InventoryConflict, InventoryDenied, Placement, State, Window
from vjstv.partnerships.packages import (
    AudienceRecord, Metric, Option, PackageAccess, PackageKind, Packages, Priority, Rate, Remedy, Request, totals,
)


FIXTURE = Path(__file__).with_name("fixtures") / "partnerships" / "package-pricing.v1.json"


def public_proof(key):
    return replace(proof(key), classification=Visibility.PUBLIC)


def rates():
    return tuple(
        Rate(key, 1, 1, "EUR", Window(NOW - timedelta(days=1), NOW + timedelta(days=3)), price,
             800, 700, 600, 500, 1000, proof(f"rate-{key}"), public_proof(f"approved-price-{key}"),
             Remedy.REVIEW_REPLACEMENT)
        for key, price in (("opening", 5500), ("closing", 4500), ("project-card", 3500), ("event-card", 3000))
    )


def request():
    return Request(campaign(), "EUR", 10_000, tuple(claim(key) for key in ("opening", "closing", "project-card", "event-card")),
                   (Priority(Placement.OPENING, 5), Priority(Placement.CLOSING, 3), Priority(Placement.PROJECT_CARD, 4)))


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.f.load()
        self.addCleanup(self.f.inventory.close)
        self.rates = rates()
        self.historical = ()
        self.reviewed = set()
        self.allowed = True
        self.service = Packages(
            self.f.inventory, rate_source=lambda *_: self.rates,
            authorize=lambda scope, campaign, access: self.allowed and scope in {BUYER, REVIEWER},
            evidence_current=lambda _, ref: ref.evidence_id not in self.f.withdrawn,
            campaign_current=lambda *_: True,
            verify_proposal=lambda scope, key, access, ref: (scope, key, access, ref.evidence_id) in self.reviewed,
            audience_source=lambda *_: self.historical, verify_audience=lambda *_: True, clock=lambda: self.f.now,
        )

    def test_exact_budget_comparison_and_known_costs(self):
        raw = json.loads(FIXTURE.read_text())
        self.rates = tuple(Rate.parse(row) for row in raw["rates"])
        compare = self.service.compare(BUYER, Request.parse(raw["request"]))
        actual = [{"kind": item.kind.value, "slots": [line.slot.id for line in item.lines],
                   "fee_minor": totals(item.lines)["price_minor"],
                   "contribution_minor": totals(item.lines)["contribution_minor"]} for item in compare.options]
        self.assertEqual(actual, raw["expected"])
        self.assertEqual([row.kind for row in compare.options], list(PackageKind))
        item = compare.options[-1]
        breakdown = totals(item.lines)
        self.assertEqual((breakdown["production_minor"], breakdown["rights_minor"],
                          breakdown["talent_minor"], breakdown["opportunity_minor"]),
                         (1600, 1400, 1200, 1000))
        self.assertEqual(breakdown["sales_commission_minor"], 900)
        self.assertEqual(Option.parse(item.to_wire()), item)

    def test_exact_search_can_skip_the_highest_priority_individual_placement(self):
        weights = (Priority(Placement.OPENING, 8), Priority(Placement.CLOSING, 5),
                   Priority(Placement.PROJECT_CARD, 5))
        self.rates = tuple(replace(row, fee_minor=6000 if row.slot == "opening" else 5000) for row in self.rates)
        proposed = replace(request(), candidates=(claim("opening"), claim("closing"), claim("project-card")),
                           priorities=weights)
        combined = next(row for row in self.service.compare(BUYER, proposed).options if row.kind is PackageKind.COMBINED)
        self.assertEqual([line.slot.id for line in combined.lines], ["closing", "project-card"])
        self.assertEqual(totals(combined.lines)["price_minor"], proposed.budget_minor)

    def test_public_draft_contains_no_costs_or_unsupported_outcomes(self):
        option = self.service.compare(BUYER, request()).options[-1]
        output = self.service.client_draft(BUYER, option)
        self.assertEqual(output["package"], "combined")
        self.assertEqual(output["flat_fee_minor"], 9000)
        self.assertEqual({row["disclosure"] for row in output["deliverables"]}, {"sponsored", "paid_partnership"})
        self.assertEqual(output["historical_measurements"], [])
        self.assertTrue(all(row["review_if_missed"] == "review_replacement_placement" for row in output["deliverables"]))
        rendered = json.dumps(output)
        for internal in ("commission", "margin", "opportunity", "conversion", "reach", "budget", "fixture/sponsorship"):
            self.assertNotIn(internal, rendered)

    def test_expired_price_and_revised_price_invalidate_option(self):
        chosen = self.service.compare(BUYER, request()).options[-1]
        expired = replace(self.rates[0], revision=2, validity=Window(NOW - timedelta(days=2), NOW))
        self.rates += (expired,)
        options = self.service.compare(BUYER, request())
        self.assertIn(("opening", "rate_stale"), options.issues)
        self.assertTrue(all("opening" not in {row.slot.id for row in item.lines} for item in options.options))
        with self.assertRaises(InventoryConflict):
            self.service.client_draft(BUYER, chosen)
        self.rates = rates()
        self.f.now += timedelta(days=3)
        with self.assertRaises(InventoryConflict):
            self.service.client_draft(BUYER, chosen)

    def test_negative_margin_unknown_inputs_and_currency_remain_distinct(self):
        first, second, third, fourth = self.rates
        self.rates = (replace(first, production_minor=50_000), replace(second, talent_minor=None),
                      replace(third, currency="USD"), replace(fourth, fee_minor=None))
        result = self.service.compare(BUYER, request())
        self.assertEqual(result.options, ())
        self.assertIn(("opening", "negative_placement_margin"), result.issues)
        self.assertIn(("project-card", "currency_conversion_unavailable"), result.issues)
        self.assertIn(("closing", "costs_or_price_unconfirmed"), result.issues)
        self.assertEqual(self.service.compare(BUYER, replace(request(), budget_minor=None)).issues,
                         (("request", "budget_unconfirmed"),))
        self.service.reconcile_economics = lambda *args: -1
        self.rates = rates()
        mismatched = self.service.compare(BUYER, request())
        self.assertEqual(len(mismatched.options), 0)
        self.assertIn(("combined", "commercial_reconciliation_required"), mismatched.issues)

    def test_history_deduplicates_and_keeps_possible_overlap_separate(self):
        option = self.service.compare(BUYER, request()).options[-1]
        channel, site = catalogue().policies
        period = Window(NOW - timedelta(days=4), NOW - timedelta(days=3))
        first = AudienceRecord("first", channel.pool, period, Metric.UNIQUE_VIEWERS, 50, "overlap", public_proof("observation-channel"))
        second = AudienceRecord("second", site.pool, period, Metric.UNIQUE_VIEWERS, 30, "overlap", public_proof("observation-site"))
        conflicted = replace(second, id="contradiction", count=19)
        self.historical = (first, first, second, conflicted, replace(conflicted, count=20),
                           replace(second, id="future", period=Window(NOW, NOW + timedelta(days=1))))
        result = self.service.client_draft(BUYER, option)
        self.assertEqual([row["count"] for row in result["historical_measurements"]], [50, 30])
        self.assertTrue(result["historical_measurements_may_overlap"])
        self.assertNotIn("total_audience", result)
        self.service.verify_audience = lambda *_: False
        self.assertEqual(self.service.client_draft(BUYER, option)["historical_measurements"], [])

    def test_historical_claims_are_surface_specific_and_rechecked_before_release(self):
        option = self.service.compare(BUYER, request()).options[-1]
        channel, site = catalogue().policies
        period = Window(NOW - timedelta(days=4), NOW - timedelta(days=3))
        observed = AudienceRecord("verified", channel.pool, period, Metric.PLAYBACK_SECONDS, 25, "fixture",
                                  public_proof("observed-playback"))
        wrong_pool = replace(observed, id="wrong-surface", pool=site.pool)
        self.historical = (observed, wrong_pool)
        result = self.service.client_draft(BUYER, option)
        self.assertEqual(len(result["historical_measurements"]), 1)
        verification_calls = 0

        def verify(scope, row):
            nonlocal verification_calls
            verification_calls += 1
            if verification_calls == 2:
                self.f.withdrawn.add(row.evidence.evidence_id)
            return True

        self.service.verify_audience = verify
        self.assertEqual(self.service.client_draft(BUYER, option)["historical_measurements"], [])

    def test_human_review_scoped_hold_cancellation_and_quote_revalidation(self):
        option = self.service.compare(BUYER, request()).options[-1]
        with self.assertRaises(InventoryDenied):
            self.service.reserve(BUYER, option, "held-package", NOW + timedelta(days=1), proof("hold-review"))
        self.reviewed.add((BUYER, option.digest, PackageAccess.HOLD, "hold-review"))
        first = self.service.reserve(BUYER, option, "held-package", NOW + timedelta(days=1), proof("hold-review"))
        self.assertEqual(first["proposal_digest"], option.digest)
        self.assertEqual(self.service.client_draft(BUYER, option, held_bundle="held-package")["flat_fee_minor"], 9000)
        self.reviewed.add((REVIEWER, option.digest, PackageAccess.APPROVE, "approved"))
        self.rates += (replace(self.rates[0], revision=2, fee_minor=5510),)
        with self.assertRaises(InventoryConflict):
            self.service.approve(REVIEWER, option, "held-package", 1, proof("approved"))
        self.rates = rates()
        result = self.service.approve(REVIEWER, option, "held-package", 1, proof("approved"))
        self.assertEqual(result["state"], State.APPROVED)
        self.f.inventory.change(BUYER, option.request.campaign, "held-package", 2, Access.CANCEL, proof("customer-cancel"))
        with self.assertRaises(InventoryDenied):
            self.service.client_draft(BUYER, option, held_bundle="held-package")

    def test_emergency_catalogue_replaces_package_and_revoked_creative_is_unavailable(self):
        first = self.service.compare(BUYER, request()).options[-1]
        stock = catalogue()
        blackout = replace(stock.policies[0], blackouts=(stock.slots[0].window,))
        self.f.inventory.install(OWNER, replace(stock, generation=2, policies=(blackout, stock.policies[1])), proof("news"))
        with self.assertRaises(InventoryConflict):
            self.service.client_draft(BUYER, first)
        compare = self.service.compare(BUYER, request())
        self.assertIn(("opening", "editorial_blackout"), compare.issues)
        self.f.blocked_slots.add("project-card")
        self.assertIn(("project-card", "clearance_required"), self.service.compare(BUYER, request()).issues)
