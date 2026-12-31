from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import unittest

from vjstv.commercial.scenario import (
    Delivery, Estimate, Offer, Recognition, Rights, Scenario, Source, SourceKind, SponsorConflict,
    compare, evaluate, sensitivity,
)
from vjstv.contracts import ContractError


FIXTURE = Path(__file__).parent / "fixtures" / "commercial" / "unit-economics.v1.json"


class ScenarioTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads(FIXTURE.read_bytes())
        self.base = Scenario.parse(self.raw)

    def inputs(self, **values):
        return {**self.base.inputs, **{key: Estimate(value, "model") if value is not None else None
                                      for key, value in values.items()}}

    def test_exact_contribution_and_break_even(self):
        report = evaluate(self.base)
        self.assertEqual(self.base.to_wire(), self.raw)
        self.assertEqual(report["projected_orders"], 5)
        self.assertEqual(report["cash_minor"]["net_customer_receipts"], 50_000)
        self.assertEqual(report["creator_total_minor"], 20_000)
        self.assertEqual(report["total_direct_costs_minor"], 38_650)
        self.assertEqual(report["contribution_minor"], 11_350)
        self.assertEqual(report["contribution_margin_bps"], 2270)
        self.assertEqual(report["break_even"], {
            "status": "calculated", "orders": 2, "opportunities": 4, "opportunity_status": "calculated",
        })
        for orders, expected in ((1, -3730), (2, 40)):
            match = evaluate(replace(self.base, inputs=self.inputs(opportunities=orders * 2)))
            self.assertEqual(match["contribution_minor"], expected)

    def test_agent_commission_does_not_count_creator_pass_through_twice(self):
        result = evaluate(replace(
            self.base, offer=Offer.BOOKING_REPRESENTATION, recognition=Recognition.AGENT,
            inputs=self.inputs(commission_bps=2000, creator_net_receipts_bps=0),
        ))
        cash = result["cash_minor"]
        self.assertEqual(cash["net_customer_receipts"], 50_000)
        self.assertEqual(cash["creator_pass_through"], 40_000)
        self.assertEqual(cash["recognized_revenue"], 10_000)
        self.assertEqual(result["creator_total_minor"], 40_000)
        self.assertEqual(result["contribution_minor"], -8650)

    def test_partially_delivered_cash_reconciles_without_double_charging_refunds(self):
        partial = replace(
            self.base, delivery=Delivery.PARTIAL,
            inputs=self.inputs(delivery_bps=5000, work_incurred_bps=7500,
                               refund_bps=1000, chargeback_bps=2000, chargeback_fee_minor=125),
        )
        result = evaluate(partial)
        cash = result["cash_minor"]
        self.assertEqual(cash["delivery_refunds"], 25_000)
        self.assertEqual(cash["other_refunds"], 2500)
        self.assertEqual(cash["chargebacks"], 4500)
        self.assertEqual(cash["net_customer_receipts"], 18_000)
        self.assertEqual(cash["payment_fees"], 1275)
        self.assertEqual(cash["gross_customer_receipts"], cash["delivery_refunds"] + cash["other_refunds"]
                         + cash["chargebacks"] + cash["net_customer_receipts"])
        self.assertEqual(result["direct_costs_minor"]["production"]["variable"], 3750)

    def test_cancelled_and_unprofitable_cases_retain_incremental_losses(self):
        cancelled = evaluate(replace(
            self.base, delivery=Delivery.CANCELLED, inputs=self.inputs(delivery_bps=0, work_incurred_bps=2500),
        ))
        self.assertEqual(cancelled["cash_minor"]["net_customer_receipts"], 0)
        self.assertEqual(cancelled["cash_minor"]["delivery_refunds"], 50_000)
        self.assertEqual(cancelled["cash_minor"]["payment_fees"], 1150)
        self.assertEqual(cancelled["direct_costs_minor"]["production"]["total"], 7250)
        self.assertLess(cancelled["contribution_minor"], 0)
        self.assertIsNone(cancelled["contribution_margin_bps"])
        self.assertEqual(cancelled["break_even"]["status"], "nonpositive_unit_contribution")
        self.assertIn("cancelled", cancelled["review"]["blockers"])
        held = evaluate(replace(self.base, offer=Offer.SPONSORED_BROADCAST, rights=Rights.REVOKED,
                                sponsor_conflict=SponsorConflict.OPEN))
        self.assertEqual(held["review"]["blockers"], ["rights_revoked", "sponsor_conflict_review_required"])

    def test_missing_and_future_assumptions_remain_visible_at_valuation(self):
        later = Source(SourceKind.ASSUMPTION, "future", "v2", date(2027, 1, 1))
        case = replace(self.base, sources={**self.base.sources, "later": later},
                       inputs={**self.inputs(opportunities=None), "price_minor": Estimate(30000, "later")})
        result = evaluate(case)
        self.assertIsNone(result["cash_minor"]["gross_customer_receipts"])
        self.assertIsNone(result["contribution_minor"])
        self.assertEqual(result["unknown_inputs"], {
            "opportunities": "no_estimate", "price_minor": "source_after_valuation",
        })
        self.assertEqual(result["review"]["status"], "hold_for_review")
        zero = evaluate(replace(case, inputs={**case.inputs, "opportunities": Estimate(0, "model")}))
        self.assertEqual(zero["contribution_minor"], -7500)
        self.assertIn("price_minor", zero["unknown_inputs"])

    def test_sensitivity_comparison_preserves_inputs_and_rejects_mixed_currency(self):
        sweep = sensitivity(self.base, "price_minor", [Estimate(5000, "model"), Estimate(15000, "model"), None])
        self.assertEqual(sweep["baseline"]["contribution_minor"], 11350)
        already_named = replace(self.base, scenario_id="sensitivity-1")
        self.assertEqual(
            sensitivity(already_named, "price_minor", [Estimate(5000, "model")])["baseline"]["scenario_id"],
            already_named.scenario_id,
        )
        self.assertEqual([row["contribution_delta_minor"] for row in sweep["comparisons"]], [-14500, 14500, None])
        self.assertEqual([row["scenario"]["break_even"]["orders"] for row in sweep["comparisons"]], [9, 2, None])
        for changes in ({"currency": "JPY"}, {"as_of": date(2026, 12, 31)},
                        {"period_end": date(2027, 2, 2)}):
            with self.subTest(changes=changes), self.assertRaises(ContractError):
                compare(self.base, (replace(self.base, scenario_id="alternative", **changes),))
        other = replace(self.base, scenario_id="alternative", unit="subscriber-month")
        self.assertIsNone(compare(self.base, (other,))["comparisons"][0]["break_even_orders_delta"])

    def test_zero_conversion_and_zero_price_preserve_defined_values(self):
        zero = evaluate(replace(self.base, inputs=self.inputs(conversion_bps=0)))
        self.assertEqual(zero["projected_orders"], 0)
        self.assertEqual(zero["break_even"]["opportunity_status"], "zero_conversion")
        self.assertEqual(zero["contribution_minor"], -7500)
        free = evaluate(replace(self.base, inputs=self.inputs(price_minor=0)))
        self.assertEqual(free["cash_minor"]["payment_fees"], 0)

    def test_invalid_money_dates_and_percentages_are_rejected(self):
        for value in (1.1, True, "100", -1):
            with self.subTest(value=value), self.assertRaises(ContractError):
                Estimate(value, "model")
        with self.assertRaises(ContractError):
            Scenario.parse(self.raw | {"as_of": "20261230"})
        with self.assertRaises(ContractError):
            replace(self.base, inputs=self.inputs(refund_bps=10001))
        with self.assertRaises(ContractError):
            replace(self.base, delivery=Delivery.PARTIAL)
        with self.assertRaises(ContractError):
            replace(self.base, inputs=self.inputs(cancellation_fee_bps=1))
