"""Reconcile synthetic cash observations against one scenario, without transaction APIs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from ..contracts import ContractError, _wire_object, opaque_id, require_version
from .scenario import CURRENCIES, Scenario, evaluate, iso_date


class EventKind(StrEnum):
    CAPTURE = "capture"
    REFUND = "refund"
    CHARGEBACK = "chargeback"
    PROCESSOR_FEE = "processor_fee"
    PROVIDER_PAYOUT = "provider_payout"
    PROVIDER_FUNDING = "provider_funding"
    CREATOR_PAYMENT = "creator_payment"
    RIGHTS_PAYMENT = "rights_payment"
    PRODUCTION_PAYMENT = "production_payment"
    SUPPORT_PAYMENT = "support_payment"


class Account(StrEnum):
    CUSTOMER = "customer"
    CLEARING = "provider_clearing"
    CASH = "platform_cash"
    PROVIDER_FEE = "provider_fee"
    CREATOR = "creator"
    RIGHTS = "rights"
    PRODUCTION = "production"
    SUPPORT = "support"


_TRANSFERS = {
    EventKind.CAPTURE: (Account.CUSTOMER, Account.CLEARING),
    EventKind.REFUND: (Account.CLEARING, Account.CUSTOMER),
    EventKind.CHARGEBACK: (Account.CLEARING, Account.CUSTOMER),
    EventKind.PROCESSOR_FEE: (Account.CLEARING, Account.PROVIDER_FEE),
    EventKind.PROVIDER_PAYOUT: (Account.CLEARING, Account.CASH),
    EventKind.PROVIDER_FUNDING: (Account.CASH, Account.CLEARING),
    EventKind.CREATOR_PAYMENT: (Account.CASH, Account.CREATOR),
    EventKind.RIGHTS_PAYMENT: (Account.CASH, Account.RIGHTS),
    EventKind.PRODUCTION_PAYMENT: (Account.CASH, Account.PRODUCTION),
    EventKind.SUPPORT_PAYMENT: (Account.CASH, Account.SUPPORT),
}
_ORDER_EVENTS = {EventKind.CAPTURE, EventKind.REFUND, EventKind.CHARGEBACK, EventKind.PROCESSOR_FEE}


@dataclass(frozen=True, slots=True)
class CashEvent:
    event_id: str
    scenario_id: str
    sequence: int
    occurred_on: date
    currency: str
    kind: EventKind
    amount_minor: int
    order_id: str | None

    def __post_init__(self):
        opaque_id(self.event_id, "cash event ID")
        opaque_id(self.scenario_id, "cash scenario ID")
        if (
            type(self.sequence) is not int or not 1 <= self.sequence < 2**53
            or type(self.occurred_on) is not date or not isinstance(self.currency, str)
            or self.currency not in CURRENCIES or not isinstance(self.kind, EventKind)
            or type(self.amount_minor) is not int or not 1 <= self.amount_minor <= 10**12
        ):
            raise ContractError("invalid cash observation")
        if self.kind in _ORDER_EVENTS:
            opaque_id(self.order_id, "order reference")
        elif self.order_id is not None:
            raise ContractError("only order cash events accept an order reference")

    @classmethod
    def parse(cls, raw):
        _wire_object(raw, {"schema_version", *cls.__dataclass_fields__})
        require_version(raw["schema_version"])
        fields = {key: value for key, value in raw.items() if key != "schema_version"}
        try:
            fields["kind"] = EventKind(fields["kind"])
            fields["occurred_on"] = iso_date(fields["occurred_on"])
            return cls(**fields)
        except (ValueError, TypeError):
            raise ContractError("invalid cash observation") from None


def _unique_events(scenario, events):
    unique, sequences = {}, set()
    for event in events:
        if (
            not isinstance(event, CashEvent) or event.scenario_id != scenario.scenario_id
            or event.currency != scenario.currency or not scenario.period_start <= event.occurred_on < scenario.period_end
        ):
            raise ContractError("cash event crosses scenario, currency or settlement period")
        previous = unique.get(event.event_id)
        if previous is not None:
            if previous != event:
                raise ContractError("conflicting duplicate cash event")
            continue
        if event.sequence in sequences:
            raise ContractError("different events reuse a cash sequence")
        unique[event.event_id] = event
        sequences.add(event.sequence)
    ordered = sorted(unique.values(), key=lambda event: event.sequence)
    if any(left.occurred_on > right.occurred_on for left, right in zip(ordered, ordered[1:])):
        raise ContractError("cash sequence contradicts posting dates")
    return ordered


def _check(event, captured, returned, balances):
    if event.kind in {EventKind.REFUND, EventKind.CHARGEBACK}:
        future_return = returned[event.order_id] + event.amount_minor
        if future_return > captured[event.order_id]:
            raise ContractError("refunds and chargebacks exceed the order's captured funds")
        returned[event.order_id] = future_return
    elif event.kind is EventKind.CAPTURE:
        captured[event.order_id] += event.amount_minor
    elif event.kind is EventKind.PROCESSOR_FEE and captured[event.order_id] == 0:
        raise ContractError("processor fees require a prior order capture")
    elif event.kind is EventKind.PROVIDER_PAYOUT and event.amount_minor > balances[Account.CLEARING]:
        raise ContractError("provider payout exceeds its clearing balance")


def reconcile(scenario: Scenario, events: Iterable[CashEvent]) -> dict:
    """Match already-observed symbolic events and conserve each currency's ledger."""
    expected = evaluate(scenario)
    planned_cash = expected["cash_minor"]
    direct = expected["direct_costs_minor"]
    planned_refunds = (planned_cash["delivery_refunds"], planned_cash["other_refunds"])
    planned = {
        "orders": expected["projected_orders"],
        "capture": planned_cash["gross_customer_receipts"],
        "refund": sum(planned_refunds) if None not in planned_refunds else None,
        "chargeback": planned_cash["chargebacks"],
        "processor_fee": planned_cash["payment_fees"],
        "creator_payment": expected["creator_total_minor"],
        "rights_payment": direct["rights"]["total"],
        "production_payment": direct["production"]["total"],
        "support_payment": direct["support"]["total"],
        "cash_contribution": expected["contribution_minor"],
    }
    balances = dict.fromkeys(Account, 0)
    captured, returned, totals = Counter(), Counter(), Counter()
    ordered = _unique_events(scenario, events)
    journal = []
    for event in ordered:
        _check(event, captured, returned, balances)
        debit, credit = _TRANSFERS[event.kind]
        balances[debit] -= event.amount_minor
        balances[credit] += event.amount_minor
        totals[event.kind] += event.amount_minor
        journal.append({
            "event_id": event.event_id, "sequence": event.sequence, "occurred_on": event.occurred_on.isoformat(),
            "kind": event.kind.value, "order_id": event.order_id, "amount_minor": event.amount_minor,
            "from_account": debit.value, "to_account": credit.value,
        })
    actual = {name: totals[name] for name in planned}
    actual["orders"] = len(captured)
    actual["cash_contribution"] = balances[Account.CASH] + balances[Account.CLEARING]
    variance = {name: actual[name] - target if target is not None else None for name, target in planned.items()}
    clearing = balances[Account.CLEARING]
    if None in variance.values():
        status = "unknown_expectations"
    elif any(variance.values()):
        status = "variance"
    elif clearing:
        status = "unsettled_provider_balance"
    else:
        status = "reconciled"
    return {
        "schema_version": "1", **scenario.coordinates(), "scenario_id": scenario.scenario_id,
        "minor_unit_exponent": CURRENCIES[scenario.currency],
        "status": status, "expected": planned, "actual": actual, "variance": variance,
        "balances_minor": {account.value: value for account, value in balances.items()},
        "ledger_conservation_minor": sum(balances.values()), "journal": journal,
    }
