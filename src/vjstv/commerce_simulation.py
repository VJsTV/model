"""Offline provider reconciliation and idempotent symbolic entitlement outbox."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from .api_policy import ApiGate, ApiRequest, Intent, PaymentKind, require_api_instant
from .contracts import ContractError, opaque_id


class OrderState(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    HELD = "held"
    REFUNDED = "refunded"


@dataclass(frozen=True, slots=True)
class PricedOrder:
    """Immutable order terms selected by the trusted local product catalogue."""

    order_id: str
    buyer_id: str
    provider_id: str
    product_id: str
    license_revision: str
    amount_minor: int
    currency: str
    entitlement_expires_at: datetime

    def __post_init__(self) -> None:
        for value in (self.order_id, self.buyer_id, self.provider_id, self.product_id, self.license_revision):
            opaque_id(value, "order identifier")
        require_api_instant(self.entitlement_expires_at)
        if (type(self.amount_minor) is not int or not 1 <= self.amount_minor <= 100_000_000
                or not isinstance(self.currency, str) or not re.fullmatch(r"[A-Z]{3}", self.currency)):
            raise ContractError("invalid priced order terms")

    @classmethod
    def _from_row(cls, row: sqlite3.Row) -> PricedOrder:
        return cls(row["order_id"], row["buyer_id"], row["provider_id"], row["product_id"],
                   row["license_revision"], row["amount_minor"], row["currency"],
                   datetime.fromisoformat(row["entitlement_expires_at"]))


@dataclass(frozen=True, slots=True)
class CallbackDecision:
    acknowledged: bool
    code: str


@dataclass(frozen=True, slots=True)
class SymbolicEntitlement:
    entitlement_id: str
    product_id: str
    license_revision: str
    expires_at: datetime


class CommerceLedger:
    """Transactional local simulation. Authority callbacks read current trusted snapshots."""

    def __init__(self, path: str | Path, *, gate: ApiGate, payment_current: Callable[[PricedOrder, datetime], bool],
                 license_current: Callable[[PricedOrder, datetime], bool]):
        self._gate = gate
        self._payment_current = payment_current
        self._license_current = license_current
        self._db = sqlite3.connect(path)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.executescript("""
                PRAGMA foreign_keys = ON;
                CREATE TABLE IF NOT EXISTS simulation_order (
                    order_id TEXT PRIMARY KEY, buyer_id TEXT NOT NULL, provider_id TEXT NOT NULL,
                    product_id TEXT NOT NULL, license_revision TEXT NOT NULL, amount_minor INTEGER NOT NULL,
                    currency TEXT NOT NULL, entitlement_expires_at TEXT NOT NULL, state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS simulation_callback (
                    provider_id TEXT NOT NULL, event_id TEXT NOT NULL, order_id TEXT NOT NULL,
                    body_fingerprint TEXT NOT NULL, disposition TEXT NOT NULL,
                    PRIMARY KEY (provider_id, event_id), FOREIGN KEY (order_id) REFERENCES simulation_order(order_id)
                );
                CREATE TABLE IF NOT EXISTS simulation_outbox (
                    order_id TEXT PRIMARY KEY, state TEXT NOT NULL, FOREIGN KEY (order_id) REFERENCES simulation_order(order_id)
                );
                CREATE TABLE IF NOT EXISTS simulation_entitlement (
                    order_id TEXT PRIMARY KEY, entitlement_id TEXT NOT NULL UNIQUE,
                    FOREIGN KEY (order_id) REFERENCES simulation_order(order_id)
                );
            """)
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise

    def _order(self, order_id: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM simulation_order WHERE order_id=?", (order_id,)).fetchone()

    def order_state(self, order_id: str) -> OrderState | None:
        """Read operator-only simulation state."""
        row = self._order(order_id)
        return OrderState(row["state"]) if row else None

    def register_order(self, order: PricedOrder) -> bool:
        """Store a server-priced order; replay is a no-op and different terms conflict."""
        if type(order) is not PricedOrder:
            raise ContractError("trusted priced order required")
        with self._transaction():
            prior = self._order(order.order_id)
            if prior is not None:
                if PricedOrder._from_row(prior) != order:
                    raise ContractError("order ID already registered with different terms")
                return False
            self._db.execute("INSERT INTO simulation_order VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')", (
                order.order_id, order.buyer_id, order.provider_id, order.product_id, order.license_revision,
                order.amount_minor, order.currency, order.entitlement_expires_at.isoformat(),
            ))
        return True

    def process_callback(self, request: ApiRequest, now: datetime) -> CallbackDecision:
        """Authenticate each delivery before consulting order or replay state."""
        if not isinstance(request, ApiRequest) or (request.method, request.path) != ("POST", "/api/checkout/webhook"):
            return CallbackDecision(False, "callback_route_required")
        decision = self._gate.authorize(request, now)
        verified = decision.admission
        if verified is None or verified.intent is not Intent.PAYMENT_CALLBACK:
            return CallbackDecision(False, decision.code)
        event = dict(verified.fields)
        fingerprint = sha256(json.dumps(event, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        kind = PaymentKind(event["kind"])
        order_id, event_id = event["order_id"], event["event_id"]
        provider_id = verified.principal
        with self._transaction():
            order = self._order(order_id)
            if order is None or order["provider_id"] != provider_id:
                return CallbackDecision(False, "order_unavailable")
            prior = self._db.execute("SELECT body_fingerprint FROM simulation_callback WHERE provider_id=? AND event_id=?",
                                     (provider_id, event_id)).fetchone()
            if prior is not None:
                if prior["body_fingerprint"] == fingerprint:
                    return CallbackDecision(True, "duplicate_callback")
                return CallbackDecision(False, "callback_id_conflict")
            terms = ("product_id", "license_revision", "amount_minor", "currency")
            if any(event[field] != order[field] for field in terms):
                return CallbackDecision(False, "order_terms_mismatch")
            changed = self._apply(order_id, OrderState(order["state"]), kind)
            code = "callback_applied" if changed else "callback_ignored"
            self._db.execute("INSERT INTO simulation_callback VALUES (?, ?, ?, ?, ?)",
                             (provider_id, event_id, order_id, fingerprint, code))
        return CallbackDecision(True, code)

    def _apply(self, order_id: str, state: OrderState, event: PaymentKind) -> bool:
        if event is PaymentKind.PAID and state is OrderState.PENDING:
            self._db.execute("UPDATE simulation_order SET state='paid' WHERE order_id=?", (order_id,))
            self._db.execute("INSERT INTO simulation_outbox VALUES (?, 'pending')", (order_id,))
            return True
        if event is PaymentKind.REFUNDED and state is not OrderState.REFUNDED:
            after = OrderState.REFUNDED
        elif event is PaymentKind.DISPUTED and state in {OrderState.PENDING, OrderState.PAID}:
            after = OrderState.HELD
        else:
            return False
        self._db.execute("UPDATE simulation_order SET state=? WHERE order_id=?", (after, order_id))
        self._db.execute("UPDATE simulation_outbox SET state='cancelled' WHERE order_id=?", (order_id,))
        return True

    def _eligible(self, row: sqlite3.Row, now: datetime) -> PricedOrder | None:
        if row["state"] != OrderState.PAID:
            return None
        order = PricedOrder._from_row(row)
        if now >= order.entitlement_expires_at:
            return None
        try:
            if self._payment_current(order, now) is True and self._license_current(order, now) is True:
                return order
        except Exception:
            return None
        return None

    def fulfill_once(self, order_id: str, now: datetime) -> SymbolicEntitlement | None:
        """Materialize one local entitlement from a paid, currently cleared outbox entry."""
        require_api_instant(now)
        opaque_id(order_id, "order_id")
        with self._transaction():
            row = self._db.execute("""
                SELECT sim.*, outbox.state AS outbox_state, entitlement.entitlement_id
                FROM simulation_order AS sim JOIN simulation_outbox AS outbox USING(order_id)
                LEFT JOIN simulation_entitlement AS entitlement USING(order_id) WHERE order_id=?
            """, (order_id,)).fetchone()
            if row is None or row["outbox_state"] == "cancelled" or (order := self._eligible(row, now)) is None:
                return None
            entitlement_id = row["entitlement_id"]
            if entitlement_id is None:
                scope = json.dumps((order.provider_id, order.order_id, order.buyer_id, order.product_id,
                                    order.license_revision), separators=(",", ":")).encode()
                entitlement_id = "entitlement:" + sha256(scope).hexdigest()
                self._db.execute("INSERT INTO simulation_entitlement VALUES (?, ?)", (order_id, entitlement_id))
                self._db.execute("UPDATE simulation_outbox SET state='fulfilled' WHERE order_id=?", (order_id,))
            return SymbolicEntitlement(entitlement_id, order.product_id, order.license_revision, order.entitlement_expires_at)

    def read_entitlement(self, order_id: str, authenticated_buyer: str, now: datetime) -> SymbolicEntitlement | None:
        """Reapply current authority before returning an entitlement to its authenticated buyer."""
        require_api_instant(now)
        opaque_id(order_id, "order_id")
        opaque_id(authenticated_buyer, "buyer_id")
        with self._transaction():
            row = self._db.execute("""
                SELECT sim.*, entitlement.entitlement_id FROM simulation_order AS sim
                JOIN simulation_entitlement AS entitlement USING(order_id) WHERE order_id=? AND buyer_id=?
            """, (order_id, authenticated_buyer)).fetchone()
            if row is None or (order := self._eligible(row, now)) is None:
                return None
            return SymbolicEntitlement(row["entitlement_id"], order.product_id, order.license_revision,
                                       order.entitlement_expires_at)
