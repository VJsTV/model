"""One-command local review rehearsal. All roles use synthetic reviewed projections."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from vjstv.agency.agent import Agent, AgentDenied
from vjstv.agency.agent_contracts import (
    Access, Approval, Artifact, Fact, Finding, Mode, Request, ReviewChoice, Role, Scope, State, Tool,
)
from vjstv.contracts import EvidenceRef, SourceRef, Visibility


FIXTURE = Path(__file__).with_name("local-agent-rehearsal.v1.json")
NOW = datetime(2027, 2, 1, tzinfo=timezone.utc)
REVIEWER = "synthetic-reviewer"


def run(project=None):
    data = json.loads(FIXTURE.read_text())
    if data["schema_version"] != "1":
        raise ValueError("unsupported rehearsal fixture")
    artifacts = {}
    fixtures = {row["request"]["scope"]["resource"]: row for row in data["tasks"]}
    revisions = {name: item["request"]["scope"]["revision"] for name, item in fixtures.items()}
    counters = {"read_only_calls": 0, "verified_reviews": 0}

    def allow(actor, scope, intent, access):
        entry = fixtures.get(scope.resource)
        return bool(
            entry and scope.revision == revisions[scope.resource] and scope.tenant == "fixture-tenant"
            and scope.policy_revision == "policy-fixture-v1" and intent.value == entry["intent"] and (
                actor == entry["actor"] and access in {Access.DRAFT, Access.READ, Access.CANCEL, Access.TOOL}
                or actor == REVIEWER and access in {Access.REVIEW, Access.READ}
            )
        )

    def read(call, cancelled):
        if cancelled():
            raise PermissionError("cancelled fixture")
        item = fixtures[call.scope.resource]
        if project is None:
            facts = tuple(Fact.parse(raw) for raw in item["tool_facts"][call.tool.value])
            ref = EvidenceRef(f"{call.scope.resource}/{call.tool.value}", call.scope.revision,
                              "synthetic/example", Visibility.PRIVATE, True)
        else:
            ref, facts = project(call, cancelled)
        pin = SourceRef(ref.evidence_id, ref.source_revision)
        artifacts[(call.scope, call.intent, pin)] = Artifact(ref, call.scope, call.intent, facts)
        counters["read_only_calls"] += 1
        return tuple(Finding(fact, (pin,)) for fact in facts)

    def verify(actor, receipt, draft):
        return actor == REVIEWER and receipt.reference.evidence_id == f"review-{receipt.task_id}"

    agent = Agent(authorize=allow, handlers={tool: read for tool in Tool},
                  lookup=lambda actor, scope, intent, pin: artifacts.get((scope, intent, pin)),
                  queue_owner=lambda *_: REVIEWER, verify_approval=verify, clock=lambda: NOW)
    try:
        cases = []
        first_receipt = None
        for item in data["tasks"]:
            task = Request.parse(item["request"])
            if task.mode is not Mode.RULES:
                raise ValueError("rehearsal requires deterministic local rules")
            artist_or_operator = item["actor"]
            agent.submit(artist_or_operator, task)
            agent.run(artist_or_operator, task.scope, task.task_id)
            card = agent.view(artist_or_operator, task.scope, task.task_id)
            if card["status"] != State.QUEUED:
                raise AssertionError(f"{task.task_id} ended in {card['status']}: {card.get('stop_reason')}")
            reviewed = None
            if item.get("review"):
                receipt = Approval(f"receipt-{task.task_id}", task.task_id, task.scope, REVIEWER,
                                   card["draft"]["proposal_digest"], NOW, NOW + timedelta(hours=5), ReviewChoice.APPROVE,
                                   EvidenceRef(f"review-{task.task_id}", "review-fixture-r1", "fixture/review",
                                               Visibility.PRIVATE, True))
                reviewed = agent.approve(REVIEWER, receipt)
                if reviewed != agent.approve(REVIEWER, receipt):
                    raise AssertionError("identical callback changed review state")
                first_receipt = first_receipt or receipt
                counters["verified_reviews"] += 1
            cases.append({"trace_id": task.trace_id, "intent": card["intent"], "role": card["role"],
                          "draft": card["draft"], "status": reviewed["status"] if reviewed else card["status"],
                          **({"approval": reviewed["approval"]} if project is not None and reviewed else {})})
        if {row["role"] for row in cases} != set(Role):
            raise AssertionError("the fixture must cover all agent roles")
        revisions[first_receipt.scope.resource] = "revised-date-r2"
        try:
            agent.approve(REVIEWER, first_receipt)
        except AgentDenied:
            stale_blocked = True
        else:
            raise AssertionError("an old approval survived the project date revision")
        return {"schema_version": "1", "replay": "synthetic-local-agent", "views": cases,
                "stale_review_blocked": stale_blocked, **counters, "external_actions": 0}
    finally:
        agent.close()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
