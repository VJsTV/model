from dataclasses import replace
from datetime import date
import json
import unittest

from evals.commercial.feasibility import FIXTURE, run, settlement_case
from vjstv.commercial.reconciliation import CashEvent, EventKind, reconcile
from vjstv.commercial.scenario import Offer
from vjstv.contracts import ContractError


class FeasibilityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_bytes())
        self.scenario, self.events = settlement_case(self.fixture)

    def test_comparative_portfolio_keeps_nine_unknown_market_cases(self):
        results = run(self.fixture)
        self.assertEqual(len(results["portfolio"]), 9)
        self.assertEqual({row["baseline"]["offer"] for row in results["portfolio"].values()}, set(Offer))
        for row in results["portfolio"].values():
            low, high, unknown = [comparison["scenario"] for comparison in row["comparisons"]]
            self.assertLessEqual(low["contribution_minor"], row["baseline"]["contribution_minor"])
            self.assertGreaterEqual(high["contribution_minor"], row["baseline"]["contribution_minor"])
            self.assertIsNone(unknown["contribution_minor"])
            self.assertTrue({"price_minor", "conversion_bps", "opportunities"} <= unknown["unknown_inputs"].keys())
        self.assertEqual(
            {key: results["campaigns"][key]["contribution_minor"] for key in
             ("profitable-completed", "unprofitable-completed", "cancelled-sponsor", "partial-festival")},
            {"profitable-completed": 11350, "unprofitable-completed": -74490,
             "cancelled-sponsor": -45660, "partial-festival": -45030},
        )
        self.assertIn("rights_revoked", results["campaigns"]["revoked-license"]["review"]["blockers"])
        self.assertIn("sponsor_conflict_review_required",
                      results["campaigns"]["sponsor-conflict"]["review"]["blockers"])
        self.assertEqual(results["campaigns"]["zero-conversion"]["projected_orders"], 0)

    def test_sale_and_refund_conserve_cash_across_order_and_creator_ledgers(self):
        report = reconcile(self.scenario, (*reversed(self.events), self.events[0], self.events[-1]))
        self.assertEqual(report, reconcile(self.scenario, self.events))
        self.assertEqual(report["status"], "reconciled")
        self.assertEqual(report["ledger_conservation_minor"], 0)
        self.assertEqual(report["balances_minor"]["customer"], 0)
        self.assertEqual(report["balances_minor"]["provider_clearing"], 0)
        self.assertEqual(report["balances_minor"]["platform_cash"], -230)
        self.assertEqual(report["balances_minor"]["provider_fee"], 230)
        self.assertEqual(report["balances_minor"]["creator"], 0)

    def test_currency_period_scope_and_conflicting_replay_are_rejected(self):
        for changed in (
            {"currency": "USD"}, {"scenario_id": "different"}, {"occurred_on": date(2027, 2, 1)},
            {"event_id": "new-event", "sequence": self.events[-1].sequence},
            {"amount_minor": 1},
        ):
            with self.subTest(changed=changed), self.assertRaises(ContractError):
                reconcile(self.scenario, (*self.events, replace(self.events[-1], **changed)))
        with self.assertRaises(ContractError):
            reconcile(self.scenario, (*self.events[:3], replace(self.events[3], amount_minor=10001)))

    def test_chargebacks_are_not_refunds_and_unfunded_clearing_is_visible(self):
        capture, fee, payout, refund, funding = self.events
        unsettled = reconcile(self.scenario, (capture, fee, payout, refund))
        self.assertEqual(unsettled["status"], "unsettled_provider_balance")
        self.assertEqual(unsettled["balances_minor"]["provider_clearing"], -10000)
        changed = reconcile(
            self.scenario, (capture, fee, payout, replace(refund, kind=EventKind.CHARGEBACK), funding),
        )
        self.assertEqual(changed["variance"]["chargeback"], 10000)
        self.assertEqual(changed["variance"]["refund"], -10000)
        self.assertEqual(changed["ledger_conservation_minor"], 0)
        self.assertEqual(changed["status"], "variance")

    def test_reject_out_of_order_cash_withdrawal_and_wrong_versions(self):
        capture, fee, payout, *_ = self.events
        with self.assertRaises(ContractError):
            reconcile(self.scenario, (capture, fee, replace(payout, amount_minor=10000)))
        with self.assertRaises(ContractError):
            reconcile(self.scenario, (replace(capture, occurred_on=date(2027, 1, 6)), fee))
        raw = self.fixture["reconciliation"]["events"][0]
        with self.assertRaises(ContractError):
            CashEvent.parse(raw | {"schema_version": "2"})
