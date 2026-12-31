"""Cross-check the scenario reconciliation with the separate callback simulator."""

from datetime import timedelta
import json

from .feasibility import FIXTURE, settlement_case
from vjstv.commercial.reconciliation import reconcile


def run():
    from test_commerce_simulation import NOW, callback, gate
    from vjstv.commerce_simulation import CommerceLedger, OrderState, PricedOrder

    scenario, events = settlement_case(json.loads(FIXTURE.read_bytes()))
    capture = events[0]
    order = PricedOrder(
        capture.order_id, "fixture-buyer", "fixture-provider", "fixture-commercial-product",
        "fixture-license-r1", capture.amount_minor, capture.currency, NOW + timedelta(hours=1),
    )
    terms = {key: getattr(order, key) for key in (
        "order_id", "product_id", "license_revision", "amount_minor", "currency",
    )}
    ledger = CommerceLedger(":memory:", gate=gate(), payment_current=lambda *_: True,
                            license_current=lambda *_: True)
    try:
        assert ledger.register_order(order)
        paid = callback(**terms)
        assert ledger.process_callback(paid, NOW).code == "callback_applied"
        assert ledger.process_callback(paid, NOW).code == "duplicate_callback"
        entitlement = ledger.fulfill_once(order.order_id, NOW)
        assert entitlement is not None
        assert entitlement == ledger.fulfill_once(order.order_id, NOW)
        refunded = callback("fixture-refund", "refunded", **terms)
        assert ledger.process_callback(refunded, NOW).code == "callback_applied"
        assert ledger.order_state(order.order_id) is OrderState.REFUNDED
        assert ledger.read_entitlement(order.order_id, order.buyer_id, NOW) is None
        result = reconcile(scenario, events)
        assert result["status"] == "reconciled" and result["ledger_conservation_minor"] == 0
        return {"schema_version": "1", "provider_outcome": "synthetic_refund",
                "symbolic_entitlement_current": False, "reconciliation": result}
    finally:
        ledger.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
