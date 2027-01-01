"""Private, finite local workflow coordinator with a durable human review queue."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from time import monotonic

from ..contracts import ContractError
from ..research_ingestion import _open_private_index
from .agent_contracts import (
    Access, Approval, Artifact, Budget, Call, Finding, Handoff, Intent, Mode, ModelReceipt, PLAN_VERSION, PLANS, Request, ReviewChoice,
    Scope, State, classify, digest, identifier, instant, permit, stable, timestamp,
)


class AgentDenied(PermissionError):
    def __init__(self):
        super().__init__("workflow scope, evidence or authority unavailable")


class AgentConflict(ContractError):
    """The operation no longer matches the current task revision."""


class ModelStop(RuntimeError):
    """A local inference adapter returned a bounded, inert stop result."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_run (
  tenant TEXT NOT NULL, task TEXT NOT NULL, trace TEXT NOT NULL, actor TEXT NOT NULL,
  scope TEXT NOT NULL, intent TEXT NOT NULL, mode TEXT NOT NULL, plan_version TEXT NOT NULL,
  request_digest TEXT NOT NULL, budget TEXT NOT NULL, deadline TEXT NOT NULL,
  status TEXT NOT NULL, reason TEXT, step INTEGER NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0,
  tokens INTEGER NOT NULL DEFAULT 0, serial INTEGER NOT NULL DEFAULT 0, lease_until TEXT,
  findings TEXT NOT NULL DEFAULT '[]', next_action TEXT, model_digest TEXT, proposal TEXT, receipt TEXT,
  PRIMARY KEY (tenant, task), UNIQUE (tenant, trace)
);
CREATE TABLE IF NOT EXISTS agent_approval (
  tenant TEXT NOT NULL, receipt TEXT NOT NULL, task TEXT NOT NULL, body TEXT NOT NULL,
  PRIMARY KEY (tenant, receipt)
);
CREATE TABLE IF NOT EXISTS agent_handoff (
  tenant TEXT NOT NULL, task TEXT NOT NULL, body TEXT NOT NULL,
  PRIMARY KEY (tenant, task)
);
"""

_TERMINAL = {State.QUEUED, State.APPROVED, State.REJECTED, State.CANCELLED, State.STOPPED}
_PUBLIC_STOPS = frozenset({
    "model_unavailable", "model_timeout", "invalid_model_output", "model_denied", "model_cancelled",
})


def _wire_time(value):
    return instant(value).isoformat()


class Agent:
    """The host binds actors, role-specific tools and the current authorization callbacks."""

    def __init__(self, path=":memory:", *, authorize, lookup, handlers, queue_owner, verify_approval,
                 model=None, clock=lambda: datetime.now(timezone.utc), review_window=timedelta(days=2)):
        if not isinstance(review_window, timedelta) or not timedelta(0) < review_window <= timedelta(days=7):
            raise ContractError("invalid review window")
        self.authorize, self.lookup, self.handlers = authorize, lookup, dict(handlers)
        self.queue_owner, self.verify_approval, self.model, self.clock = queue_owner, verify_approval, model, clock
        self.review_window = review_window
        self._db = _open_private_index(path)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)

    def close(self):
        self._db.close()

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.rollback()
            raise
        else:
            self._db.commit()

    def _permitted(self, actor, scope, intent, access):
        identifier(actor)
        return permit(self.authorize, actor, scope, intent, access)

    def _require(self, actor, scope, intent, access):
        if not self._permitted(actor, scope, intent, access):
            raise AgentDenied()

    def _head(self, scope, task):
        return self._db.execute(
            "SELECT actor, intent, scope, plan_version FROM agent_run WHERE tenant=? AND task=?",
            (scope.tenant, task),
        ).fetchone()

    def _row(self, actor, scope, task, access, *, owner=False):
        identifier(task)
        head = self._head(scope, task)
        if (head is None or head["scope"] != stable(asdict(scope)) or head["plan_version"] != PLAN_VERSION
                or owner and head["actor"] != actor):
            raise AgentDenied()
        self._require(actor, scope, Intent(head["intent"]), access)
        return self._db.execute("SELECT * FROM agent_run WHERE tenant=? AND task=?", (scope.tenant, task)).fetchone()

    def _change(self, scope, task, **fields):
        names = {
            "status", "reason", "step", "calls", "tokens", "serial", "lease_until",
            "findings", "next_action", "model_digest", "proposal", "receipt",
        }
        if not fields or not fields.keys() <= names:
            raise ContractError("invalid workflow transition")
        assignments = ", ".join(f"{key}=?" for key in fields)
        self._db.execute(f"UPDATE agent_run SET {assignments} WHERE tenant=? AND task=?",
                         (*fields.values(), scope.tenant, task))

    @staticmethod
    def _findings(row):
        return tuple(Finding.parse(item) for item in json.loads(row["findings"]))

    def _current(self, actor, scope, intent, findings):
        for finding in findings:
            for pin in finding.sources:
                try:
                    record = self.lookup(actor, scope, intent, pin)
                except Exception:
                    return False
                if not isinstance(record, Artifact) or not record.admits(scope, intent, pin, finding.fact):
                    return False
        return True

    def _handoff(self, scope, task):
        row = self._db.execute("SELECT body FROM agent_handoff WHERE tenant=? AND task=?", (scope.tenant, task)).fetchone()
        return Handoff.parse(json.loads(row["body"])) if row is not None else None

    def _handoff_current(self, actor, scope, handoff):
        seen = set()
        while handoff is not None:
            if handoff.source_task in seen:
                return False
            seen.add(handoff.source_task)
            try:
                source = self._row(actor, scope, handoff.source_task, Access.READ)
                if source["actor"] != actor:
                    self._require(actor, scope, Intent(source["intent"]), Access.REVIEW)
                card = self._card(actor, scope, source, check_handoff=False)
            except AgentDenied:
                return False
            if (source["status"] != State.APPROVED or card.get("status") != State.APPROVED
                    or card.get("approval", {}).get("id") != handoff.approval_id
                    or card.get("draft", {}).get("proposal_digest") != handoff.proposal_digest):
                return False
            actor = source["actor"]
            handoff = self._handoff(scope, source["task"])
        return True

    def _summary(self, row):
        plan = PLANS[Intent(row["intent"])]
        return {
            "schema_version": "1", "task_id": row["task"], "trace_id": row["trace"],
            "intent": row["intent"], "role": plan.role.value, "policy_revision": json.loads(row["scope"])["policy_revision"],
            "plan_version": row["plan_version"], "status": row["status"], "stop_reason": row["reason"],
            "step": row["step"], "calls_used": row["calls"], "model_tokens_reserved": row["tokens"],
            "plan": [tool.value for tool in plan.tools]
            + (["local_model_review"] if row["mode"] == Mode.MODEL else []) + ["human_review_queue"],
        }

    def submit(self, actor, request: Request):
        if not isinstance(request, Request):
            raise ContractError("expected a typed local request")
        intent = classify(request.instruction)
        if intent is None:
            return {"schema_version": "1", "task_id": request.task_id, "trace_id": request.trace_id,
                    "status": "clarify", "question": (
                        "Which one task should I prepare: review talent, find projects, staff a brief, review brands, "
                        "compare packages, review delivery, review programming, compare economics, or review engineering?"
                    )}
        scope = request.scope
        self._require(actor, scope, intent, Access.DRAFT)
        payload = asdict(request)
        if request.handoff is None:
            del payload["handoff"]
        key = digest({"actor": actor, **payload, "plan": PLAN_VERSION})
        with self._transaction():
            if not self._handoff_current(actor, scope, request.handoff):
                raise AgentDenied()
            prior = self._head(scope, request.task_id)
            if prior is not None:
                row = self._row(actor, scope, request.task_id, Access.DRAFT, owner=True)
                if row["request_digest"] != key:
                    raise AgentConflict("task identifier already binds a different request")
                return self._summary(row)
            deadline = instant(self.clock()) + timedelta(milliseconds=request.budget.wall_ms)
            try:
                self._db.execute("""
                    INSERT INTO agent_run (tenant, task, trace, actor, scope, intent, mode, plan_version,
                                           request_digest, budget, deadline, status)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """, (scope.tenant, request.task_id, request.trace_id, actor, stable(asdict(scope)), intent.value,
                      request.mode.value, PLAN_VERSION, key, stable(asdict(request.budget)), _wire_time(deadline), State.READY))
            except sqlite3.IntegrityError:
                raise AgentConflict("trace identifier already binds another workflow") from None
            if request.handoff is not None:
                self._db.execute("INSERT INTO agent_handoff VALUES (?,?,?)",
                                 (scope.tenant, request.task_id, stable(asdict(request.handoff))))
            return self._summary(self._row(actor, scope, request.task_id, Access.DRAFT, owner=True))

    def _stop(self, scope, task, state, reason):
        self._change(scope, task, status=state, reason=reason, lease_until=None)

    def _claim(self, actor, scope, task, retry):
        with self._transaction():
            row = self._row(actor, scope, task, Access.DRAFT, owner=True)
            now = instant(self.clock())
            state = State(row["status"])
            if state in _TERMINAL or state is State.PAUSED and not retry:
                return row, None
            if not self._handoff_current(actor, scope, self._handoff(scope, task)):
                self._stop(scope, task, State.STOPPED, "handoff_stale")
                return self._row(actor, scope, task, Access.DRAFT, owner=True), None
            if now >= timestamp(row["deadline"]):
                self._stop(scope, task, State.STOPPED, "deadline_exhausted")
                return self._row(actor, scope, task, Access.DRAFT, owner=True), None
            if state is State.RUNNING and now < timestamp(row["lease_until"]):
                return row, None
            intent = Intent(row["intent"])
            steps = PLANS[intent].tools
            index = row["step"]
            is_tool = index < len(steps)
            is_model = index == len(steps) and row["mode"] == Mode.MODEL
            budget = Budget.parse(json.loads(row["budget"]))
            reserved_tokens = min(256, budget.model_tokens - row["tokens"]) if is_model else 0
            if ((is_tool or is_model) and row["calls"] >= budget.calls) or (is_model and reserved_tokens == 0):
                self._stop(scope, task, State.STOPPED, "execution_budget_exhausted")
                return self._row(actor, scope, task, Access.DRAFT, owner=True), None
            deadline = min(now + timedelta(milliseconds=budget.step_ms), timestamp(row["deadline"]))
            self._change(scope, task, status=State.RUNNING, reason=None, serial=row["serial"] + 1,
                         calls=row["calls"] + (is_tool or is_model), tokens=row["tokens"] + reserved_tokens,
                         lease_until=_wire_time(deadline))
            active = self._row(actor, scope, task, Access.DRAFT, owner=True)
            return active, (intent, steps[index] if is_tool else None, is_model, reserved_tokens, deadline)

    def _draft(self, actor, scope, row, intent, findings):
        owner = self.queue_owner(actor, scope, intent)
        identifier(owner)
        card = {
            "schema_version": "1", "task_id": row["task"], "trace_id": row["trace"],
            "intent": intent.value, "role": PLANS[intent].role.value, "scope": asdict(scope),
            "owner": owner, "due_at": _wire_time(instant(self.clock()) + self.review_window),
            "reason": "review_evidence_and_scope", "correction_path": "return_and_submit_revised_request",
            "next_action": row["next_action"] or PLANS[intent].next_actions[0].value,
            "findings": [item.to_wire() for item in findings], "plan_version": PLAN_VERSION,
            "model_digest": row["model_digest"],
        }
        handoff = self._handoff(scope, row["task"])
        if handoff is not None:
            card["handoff"] = asdict(handoff)
        return card

    def advance(self, actor, scope: Scope, task, *, retry=False):
        """Execute at most one claim. Recovery uses a new fence and the same logical operation ID."""
        row, claimed = self._claim(actor, scope, task, retry)
        if claimed is None:
            return self._summary(row)
        intent, tool, is_model, reserved_tokens, deadline = claimed
        serial = row["serial"]
        local_deadline = monotonic() + max(0, (deadline - instant(self.clock())).total_seconds())
        operation_id = digest({"scope": asdict(scope), "task": task, "request": row["request_digest"],
                               "step": row["step"], "plan": PLAN_VERSION})
        model_receipt, draft, added = None, None, ()
        stop = None

        def cancelled():
            active = self._db.execute(
                "SELECT serial,status FROM agent_run WHERE tenant=? AND task=?", (scope.tenant, task)
            ).fetchone()
            return (active is None or active["serial"] != serial or active["status"] != State.RUNNING
                    or instant(self.clock()) >= deadline or monotonic() >= local_deadline or not self._permitted(actor, scope, intent, Access.DRAFT))

        existing = self._findings(row)
        try:
            if not self._current(actor, scope, intent, existing):
                stop = State.STOPPED, "evidence_stale"
            elif tool is not None:
                self._require(actor, scope, intent, Access.TOOL)
                handler = self.handlers.get(tool)
                if handler is None:
                    stop = State.PAUSED, "tool_unavailable"
                else:
                    call = Call(operation_id, row["trace"], scope, actor, intent, tool, 16, deadline)
                    added = handler(call, cancelled)
                    if not call.accepts(added) or not self._current(actor, scope, intent, added):
                        added = ()
                        stop = State.STOPPED, "tool_output_denied"
            elif is_model:
                if self.model is None:
                    stop = State.PAUSED, "model_unavailable"
                else:
                    allowed = PLANS[intent].next_actions
                    model_receipt = self.model(operation_id, intent, allowed, reserved_tokens, deadline, cancelled)
                    if not isinstance(model_receipt, ModelReceipt) or model_receipt.action not in allowed:
                        stop = State.STOPPED, "invalid_model_output"
            elif existing:
                draft = self._draft(actor, scope, row, intent, existing)
            else:
                stop = State.STOPPED, "insufficient_evidence"
        except ModelStop as error:
            reason = str(error) if str(error) in _PUBLIC_STOPS else "model_unavailable"
            stop = (State.STOPPED if reason in {"invalid_model_output", "model_denied"} else State.PAUSED), reason
        except AgentDenied:
            stop = State.STOPPED, "permission_changed"
        except Exception:
            stop = State.PAUSED, "tool_failed"

        with self._transaction():
            head = self._db.execute("SELECT * FROM agent_run WHERE tenant=? AND task=?",
                                    (scope.tenant, task)).fetchone()
            if head["serial"] != serial or head["status"] != State.RUNNING:
                self._require(actor, scope, intent, Access.DRAFT)
                return self._summary(head)
            now = instant(self.clock())
            if not self._permitted(actor, scope, intent, Access.DRAFT):
                self._stop(scope, task, State.STOPPED, "permission_changed")
                return {"schema_version": "1", "status": State.STOPPED.value, "stop_reason": "permission_changed",
                        "task_id": task, "trace_id": row["trace"]}
            if now >= timestamp(row["deadline"]):
                stop = State.STOPPED, "deadline_exhausted"
            elif now >= deadline or monotonic() >= local_deadline:
                stop = State.PAUSED, "step_timeout"
            elif not self._handoff_current(actor, scope, self._handoff(scope, task)):
                stop = State.STOPPED, "handoff_stale"
            elif not self._current(actor, scope, intent, (*existing, *added)):
                stop = State.STOPPED, "evidence_stale"
            elif tool is not None and not self._permitted(actor, scope, intent, Access.TOOL):
                stop = State.STOPPED, "permission_changed"
            if stop is not None:
                self._stop(scope, task, *stop)
            elif draft is not None:
                draft["proposal_digest"] = digest(draft)
                self._change(scope, task, status=State.QUEUED, reason=None, lease_until=None,
                             step=row["step"] + 1, proposal=stable(draft))
            else:
                facts = tuple(dict.fromkeys((*existing, *added)))
                self._change(scope, task, status=State.READY, reason=None, lease_until=None, step=row["step"] + 1,
                             next_action=model_receipt.action.value if model_receipt is not None else row["next_action"],
                             model_digest=model_receipt.manifest_digest if model_receipt is not None else row["model_digest"],
                             findings=stable([item.to_wire() for item in facts]))
            return self._summary(self._row(actor, scope, task, Access.DRAFT, owner=True))

    def run(self, actor, scope, task, *, retry=False):
        current = self.advance(actor, scope, task, retry=retry)
        while current["status"] == State.READY:
            current = self.advance(actor, scope, task)
        return current

    def cancel(self, actor, scope, task):
        with self._transaction():
            row = self._row(actor, scope, task, Access.CANCEL, owner=True)
            if row["status"] not in {State.APPROVED, State.REJECTED, State.CANCELLED, State.STOPPED}:
                self._change(scope, task, status=State.CANCELLED, reason="cancelled_by_operator", lease_until=None,
                             serial=row["serial"] + 1)
            return self._summary(self._row(actor, scope, task, Access.CANCEL, owner=True))

    def _card(self, actor, scope, row, *, check_handoff=True):
        result = self._summary(row)
        if row["proposal"] is None or row["status"] not in {State.QUEUED, State.APPROVED, State.REJECTED}:
            return result
        intent = Intent(row["intent"])
        card = json.loads(row["proposal"])
        if check_handoff and not self._handoff_current(row["actor"], scope, self._handoff(scope, row["task"])):
            return {**result, "status": State.STOPPED.value, "stop_reason": "handoff_stale"}
        if (timestamp(card["due_at"]) <= instant(self.clock())
                or not self._current(actor, scope, intent, self._findings(row))):
            return {**result, "status": State.STOPPED.value, "stop_reason": "review_evidence_or_deadline_stale"}
        if row["receipt"] is not None:
            approval = Approval.parse(json.loads(row["receipt"]))
            if (instant(approval.expires_at) <= instant(self.clock())
                    or not self._permitted(approval.reviewer, scope, intent, Access.REVIEW)
                    or not permit(self.verify_approval, approval.reviewer, approval, card)):
                return {**result, "status": State.STOPPED.value, "stop_reason": "approval_stale"}
            receipt = approval.to_wire()
            receipt["reference"] = {"evidence_id": approval.reference.evidence_id,
                                    "source_revision": approval.reference.source_revision}
            result["approval"] = receipt
        return {**result, "draft": card}

    def view(self, actor, scope, task):
        row = self._row(actor, scope, task, Access.READ)
        if row["actor"] != actor:
            self._require(actor, scope, Intent(row["intent"]), Access.REVIEW)
        result = self._card(actor, scope, row)
        self._require(actor, scope, Intent(row["intent"]), Access.READ)
        if row["actor"] != actor:
            self._require(actor, scope, Intent(row["intent"]), Access.REVIEW)
        return result

    def queue(self, actor, scope, intent):
        if not isinstance(intent, Intent):
            raise ContractError("queue requires a workflow intent")
        self._require(actor, scope, intent, Access.REVIEW)
        rows = self._db.execute(
            "SELECT * FROM agent_run WHERE tenant=? AND scope=? AND intent=? AND plan_version=? AND status=? ORDER BY task",
            (scope.tenant, stable(asdict(scope)), intent.value, PLAN_VERSION, State.QUEUED),
        )
        cards = tuple(card for row in rows if (card := self._card(actor, scope, row)).get("draft") is not None)
        self._require(actor, scope, intent, Access.REVIEW)
        return cards

    def approve(self, actor, approval: Approval):
        if not isinstance(approval, Approval) or actor != approval.reviewer:
            raise AgentDenied()
        scope, task = approval.scope, approval.task_id
        body = stable(approval.to_wire())
        with self._transaction():
            row = self._row(actor, scope, task, Access.REVIEW)
            now = instant(self.clock())
            if (row["actor"] == actor or row["proposal"] is None
                    or not instant(approval.decided_at) <= now < instant(approval.expires_at)):
                raise AgentDenied()
            card = json.loads(row["proposal"])
            if (approval.proposal_digest != card["proposal_digest"] or now >= timestamp(card["due_at"])
                    or instant(approval.expires_at) > timestamp(card["due_at"])
                    or not self._handoff_current(row["actor"], scope, self._handoff(scope, task))
                    or not self._current(actor, scope, Intent(row["intent"]), self._findings(row))
                    or not permit(self.verify_approval, actor, approval, card)):
                raise AgentDenied()
            previous = self._db.execute("SELECT task,body FROM agent_approval WHERE tenant=? AND receipt=?",
                                        (scope.tenant, approval.id)).fetchone()
            if previous is not None:
                if previous["task"] == task and previous["body"] == body and row["receipt"] == body:
                    return self._card(actor, scope, row)
                raise AgentConflict("approval identifier already binds another review")
            if row["status"] != State.QUEUED:
                raise AgentConflict("workflow is no longer queued")
            self._db.execute("INSERT INTO agent_approval VALUES (?,?,?,?)", (scope.tenant, approval.id, task, body))
            state = State.APPROVED if approval.choice is ReviewChoice.APPROVE else State.REJECTED
            self._change(scope, task, status=state, receipt=body, serial=row["serial"] + 1)
            return self._card(actor, scope, self._row(actor, scope, task, Access.REVIEW))
