from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from test_api_policy import NOW, callback_body, gate, post, signed_test_receipt
from vjstv.api_policy import ApiRequest, Authentication
from vjstv.commerce_simulation import CommerceLedger, OrderState, PricedOrder
from vjstv.contracts import ContractError


def order():
    return PricedOrder("order-1", "fixture-buyer", "fixture-provider", "synthetic-pack", "rights-r1",
                       1500, "EUR", NOW + timedelta(minutes=10))


def callback(event_id="evt-paid", kind="paid", **changes):
    return post("/api/checkout/webhook", {**callback_body(), "event_id": event_id, "kind": kind, **changes})


class CommerceSimulationTests(unittest.TestCase):
    def setUp(self):
        self.payment_current = True
        self.license_current = True
        self.ledger = self.ledger_with()
        self.addCleanup(self.ledger.close)

    def ledger_with(self, path=":memory:", **changes):
        settings = dict(gate=gate(), payment_current=lambda _, now: self.payment_current,
                        license_current=lambda _, now: self.license_current)
        settings.update(changes)
        return CommerceLedger(path, **settings)

    def test_paid_order_and_same_callback_create_one_entitlement(self):
        self.assertTrue(self.ledger.register_order(order()))
        self.assertFalse(self.ledger.register_order(order()))
        with self.assertRaises(ContractError):
            self.ledger.register_order(replace(order(), amount_minor=1))
        request = callback()
        self.assertEqual(self.ledger.process_callback(request, NOW).code, "callback_applied")
        formatted = replace(request, raw_body=request.raw_body + b"\n")
        self.assertEqual(self.ledger.process_callback(formatted, NOW).code, "duplicate_callback")
        self.assertEqual(self.ledger.process_callback(callback(kind="refunded"), NOW).code, "callback_id_conflict")
        self.assertIsNone(self.ledger.read_entitlement("order-1", "fixture-buyer", NOW))
        fulfillment = self.ledger.fulfill_once("order-1", NOW)
        self.assertIsNotNone(fulfillment)
        self.assertEqual(fulfillment, self.ledger.fulfill_once("order-1", NOW + timedelta(seconds=1)))
        self.assertEqual(fulfillment, self.ledger.read_entitlement("order-1", "fixture-buyer", NOW))
        self.assertIsNone(self.ledger.read_entitlement("order-1", "another-buyer", NOW))
        self.assertEqual(self.ledger._db.execute("SELECT COUNT(*) FROM simulation_entitlement").fetchone()[0], 1)

    def test_replay_matrix_supports_refund_first_and_dispute_hold(self):
        fixture = Path(__file__).parent / "fixtures" / "commerce_callback_replay_v1.json"
        cases = json.loads(fixture.read_text())["scenarios"]
        for name, case in cases.items():
            with self.subTest(case=name):
                ledger = self.ledger_with()
                try:
                    ledger.register_order(order())
                    for (event_id, kind), expected in zip(case["events"], case["codes"], strict=True):
                        self.assertEqual(ledger.process_callback(callback(event_id, kind), NOW).code, expected)
                    self.assertEqual(ledger.order_state("order-1").value, case["state"])
                    self.assertIsNone(ledger.fulfill_once("order-1", NOW))
                finally:
                    ledger.close()

    def test_refund_cancels_fulfilled_access_and_late_payment_cannot_reopen(self):
        self.ledger.register_order(order())
        self.assertTrue(self.ledger.process_callback(callback(), NOW).acknowledged)
        self.assertIsNotNone(self.ledger.fulfill_once("order-1", NOW))
        self.assertTrue(self.ledger.process_callback(callback("refund-a", "refunded"), NOW).acknowledged)
        self.assertEqual(self.ledger.process_callback(callback("late-paid"), NOW).code, "callback_ignored")
        self.assertIsNone(self.ledger.read_entitlement("order-1", "fixture-buyer", NOW))
        self.assertIsNone(self.ledger.fulfill_once("order-1", NOW))
        self.assertEqual(self.ledger._db.execute("SELECT state FROM simulation_outbox").fetchone()[0], "cancelled")

    def test_provider_terms_scope_and_authentication_fail_before_state_changes(self):
        self.ledger.register_order(order())
        for field in ({"amount_minor": 1}, {"currency": "USD"}, {"product_id": "different"}, {"license_revision": "new"}):
            with self.subTest(field=field):
                self.assertEqual(self.ledger.process_callback(callback(**field), NOW).code, "order_terms_mismatch")
        self.assertEqual(self.ledger.process_callback(ApiRequest("GET", "/api/subscribe/confirm"), NOW).code,
                         "callback_route_required")
        self.assertEqual(self.ledger.process_callback(callback(order_id="missing"), NOW).code, "order_unavailable")
        request = callback()
        proof = signed_test_receipt(Authentication.PAYMENT_PROVIDER, request)
        wrong_account = self.ledger_with(gate=gate(authenticate=lambda *_: replace(proof, principal="other-provider")))
        self.addCleanup(wrong_account.close)
        wrong_account.register_order(order())
        self.assertEqual(wrong_account.process_callback(request, NOW).code, "order_unavailable")
        self.assertIs(wrong_account.order_state("order-1"), OrderState.PENDING)
        self.assertIs(self.ledger.order_state("order-1"), OrderState.PENDING)
        self.assertEqual(self.ledger._db.execute("SELECT COUNT(*) FROM simulation_callback").fetchone()[0], 0)

    def test_stale_or_altered_authenticated_callback_cannot_probe_replay_state(self):
        request = callback()
        proof = signed_test_receipt(Authentication.PAYMENT_PROVIDER, request)
        ledger = self.ledger_with(gate=gate(authenticate=lambda *_: proof))
        self.addCleanup(ledger.close)
        ledger.register_order(order())
        self.assertEqual(ledger.process_callback(request, NOW).code, "callback_applied")
        self.assertEqual(ledger.process_callback(request, proof.expires_at).code, "authentication_denied")
        self.assertEqual(ledger.process_callback(replace(request, raw_body=request.raw_body + b" "), NOW).code,
                         "authentication_denied")
        self.assertEqual(ledger._db.execute("SELECT COUNT(*) FROM simulation_callback").fetchone()[0], 1)

    def test_current_permission_and_provider_proof_are_required_for_entitlement(self):
        self.ledger.register_order(order())
        self.ledger.process_callback(callback(), NOW)
        self.license_current = False
        self.assertIsNone(self.ledger.fulfill_once("order-1", NOW))
        self.license_current = True
        self.payment_current = False
        self.assertIsNone(self.ledger.fulfill_once("order-1", NOW))
        self.payment_current = True
        self.assertIsNotNone(self.ledger.fulfill_once("order-1", NOW))
        self.assertIsNone(self.ledger.read_entitlement("order-1", "fixture-buyer", order().entitlement_expires_at))
        self.license_current = False
        self.assertIsNone(self.ledger.read_entitlement("order-1", "fixture-buyer", NOW))

    def test_outage_and_failed_commit_do_not_leave_partial_fulfillment(self):
        self.ledger.register_order(order())
        self.ledger._db.execute("""
            CREATE TRIGGER synthetic_interrupt BEFORE INSERT ON simulation_callback
            BEGIN SELECT RAISE(ABORT, 'synthetic callback write interruption'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.process_callback(callback(), NOW)
        self.assertIs(self.ledger.order_state("order-1"), OrderState.PENDING)
        self.assertEqual(self.ledger._db.execute("SELECT COUNT(*) FROM simulation_outbox").fetchone()[0], 0)
        self.ledger._db.execute("DROP TRIGGER synthetic_interrupt")
        self.assertEqual(self.ledger.process_callback(callback(), NOW).code, "callback_applied")

        def unavailable(*_):
            raise RuntimeError("synthetic provider outage")
        # Authority outages are indistinguishable from unavailable access at the fulfillment boundary.
        outage = self.ledger_with(payment_current=unavailable)
        self.addCleanup(outage.close)
        outage.register_order(order())
        self.assertTrue(outage.process_callback(callback(), NOW).acknowledged)
        self.assertIsNone(outage.fulfill_once("order-1", NOW))
        self.assertEqual(outage._db.execute("SELECT state FROM simulation_outbox").fetchone()[0], "pending")

    def test_concurrent_deliveries_and_outbox_consumption_are_idempotent(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "commerce.sqlite3"
            seed = self.ledger_with(path)
            seed.register_order(order())
            seed.close()
            start = Barrier(2)

            def attempt(_):
                connection = self.ledger_with(path)
                try:
                    start.wait(timeout=5)
                    decision = connection.process_callback(callback(), NOW)
                    return decision.code, connection.fulfill_once("order-1", NOW)
                finally:
                    connection.close()

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = tuple(pool.map(attempt, range(2)))
            self.assertCountEqual([code for code, _ in outcomes], ["callback_applied", "duplicate_callback"])
            self.assertIsNotNone(outcomes[0][1])
            self.assertEqual(outcomes[0][1], outcomes[1][1])
            reopened = self.ledger_with(path)
            try:
                self.assertEqual(reopened.process_callback(callback(), NOW).code, "duplicate_callback")
                self.assertEqual(reopened._db.execute("SELECT COUNT(*) FROM simulation_outbox").fetchone()[0], 1)
                self.assertEqual(reopened._db.execute("SELECT COUNT(*) FROM simulation_entitlement").fetchone()[0], 1)
            finally:
                reopened.close()

    def test_restored_paid_snapshot_cannot_revive_refunded_access(self):
        with TemporaryDirectory() as directory:
            live = self.ledger_with(Path(directory) / "live.sqlite3")
            backup_path = Path(directory) / "backup.sqlite3"
            try:
                live.register_order(order())
                live.process_callback(callback(), NOW)
                self.assertIsNotNone(live.fulfill_once("order-1", NOW))
                backup = sqlite3.connect(backup_path)
                try:
                    live._db.backup(backup)
                finally:
                    backup.close()
                live.process_callback(callback("refund", "refunded"), NOW)
                self.payment_current = False
            finally:
                live.close()
            restored = self.ledger_with(backup_path)
            try:
                self.assertIs(restored.order_state("order-1"), OrderState.PAID)
                self.assertIsNone(restored.read_entitlement("order-1", "fixture-buyer", NOW))
                self.assertIsNone(restored.fulfill_once("order-1", NOW))
            finally:
                restored.close()
