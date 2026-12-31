"""Typed, reference-only requests and a local human approval queue."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import uuid4

from .policy import Action, AgencyContext, AgencyDenied, AgencyPolicy, Field, _ids, _instant
from ..contracts import ContractError, require_version


_PROPOSABLE = {Action.READ, Action.SHORTLIST, Action.DRAFT, Action.REVIEW, Action.EXPORT}


@dataclass(frozen=True, slots=True)
class ProposalRequest:
    context: AgencyContext
    action: Action
    record_id: str

    def __post_init__(self):
        if (
            not isinstance(self.context, AgencyContext) or not isinstance(self.action, Action)
            or self.action not in _PROPOSABLE
        ):
            raise ContractError("invalid agency proposal")
        _ids(self.record_id)

    def to_wire(self) -> dict:
        return {
            "schema_version": "1",
            "context": self.context.to_wire(),
            "action": self.action.value,
            "record_id": self.record_id,
        }


    @classmethod
    def parse(cls, raw: Mapping) -> ProposalRequest:
        if not isinstance(raw, Mapping) or raw.keys() != {"schema_version", "context", "action", "record_id"}:
            raise ContractError("invalid agency proposal fields")
        require_version(raw["schema_version"])
        try:
            return cls(AgencyContext.parse(raw["context"]), Action(raw["action"]), raw["record_id"])
        except (ValueError, TypeError):
            raise ContractError("invalid agency proposal") from None


@dataclass(frozen=True, slots=True)
class ProposalReceipt:
    proposal_id: str
    project_revision: str
    digest: str
    approval_id: str | None = None

    def to_wire(self) -> dict:
        return {
            "schema_version": "1",
            "proposal_id": self.proposal_id,
            "project_revision": self.project_revision,
            "digest": self.digest,
            "approval_id": self.approval_id,
        }


@dataclass(frozen=True, slots=True)
class ReviewItem:
    receipt: ProposalReceipt
    action: Action
    record_id: str
    fields: frozenset[Field]


_SQL = """
CREATE TABLE IF NOT EXISTS agency_proposal (
  proposal TEXT PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL,
  subject TEXT NOT NULL, purpose TEXT NOT NULL, request TEXT NOT NULL,
  project_revision TEXT NOT NULL, digest TEXT NOT NULL,
  approval TEXT, reviewer TEXT, reviewer_context TEXT
);
"""


class ProposalQueue:
    def __init__(self, policy: AgencyPolicy) -> None:
        self._policy = policy
        with policy._transaction() as db:
            db.execute(_SQL)

    def generate(self, principal: str, request: ProposalRequest) -> ProposalReceipt:
        """Create a reviewable proposal without placing values or brief text in it."""
        _ids(principal)
        if not isinstance(request, ProposalRequest):
            raise AgencyDenied()
        context = request.context
        with self._policy._transaction() as db:
            revision = self._policy._authorize(
                db, principal, context, request.action, _instant(self._policy._clock()),
            )
            values = {}
            if revision is not None:
                values = self._policy._project_values(db, context, request.record_id)
            if set(values) != context.field_scope or self._policy._authorize(
                db, principal, context, request.action, _instant(self._policy._clock()),
            ) != revision:
                raise AgencyDenied()
            proposal_id = uuid4().hex
            payload = json.dumps(request.to_wire(), sort_keys=True, separators=(",", ":"))
            digest = sha256(json.dumps([proposal_id, revision, payload]).encode()).hexdigest()
            db.execute(
                "INSERT INTO agency_proposal "
                "(proposal, tenant, project, subject, purpose, request, project_revision, digest) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (proposal_id, context.tenant_id, context.project_id, context.subject_id,
                 context.purpose, payload, revision, digest),
            )
            self._policy._audit(db, principal, context, request.action, True)
            return ProposalReceipt(proposal_id, revision, digest)

    def _lookup(self, db, principal, context, proposal_id, action, now):
        if self._policy._authorize(db, principal, context, action, now) is None:
            raise AgencyDenied()
        row = db.execute(
            "SELECT * FROM agency_proposal WHERE proposal=? AND tenant=? AND project=? AND subject=? "
            "AND purpose=?", (proposal_id, context.tenant_id, context.project_id, context.subject_id,
                              context.purpose),
        ).fetchone()
        if row is None:
            raise AgencyDenied()
        request = ProposalRequest.parse(json.loads(row["request"]))
        author = request.context
        if (
            not author.field_scope <= context.field_scope
            or self._policy._authorize(db, author.actor_id, author, request.action, now)
            != row["project_revision"]
        ):
            raise AgencyDenied()
        if row["approval"] is not None:
            reviewer = AgencyContext.parse(json.loads(row["reviewer_context"]))
            if self._policy._authorize(db, row["reviewer"], reviewer, Action.APPROVE, now) != row["project_revision"]:
                raise AgencyDenied()
        return row, author.actor_id

    def review(self, principal: str, context: AgencyContext, proposal_id: str) -> ReviewItem:
        _ids(principal, proposal_id)
        with self._policy._transaction() as db:
            row, _ = self._lookup(
                db, principal, context, proposal_id, Action.REVIEW, _instant(self._policy._clock()),
            )
            self._policy._audit(db, principal, context, Action.REVIEW, True)
            request = ProposalRequest.parse(json.loads(row["request"]))
            receipt = ProposalReceipt(proposal_id, row["project_revision"], row["digest"], row["approval"])
            return ReviewItem(receipt, request.action, request.record_id, request.context.field_scope)

    def approve(
        self, principal: str, context: AgencyContext, proposal_id: str, expected_digest: str,
    ) -> ProposalReceipt:
        _ids(principal, proposal_id)
        with self._policy._transaction() as db:
            row, author = self._lookup(
                db, principal, context, proposal_id, Action.APPROVE, _instant(self._policy._clock()),
            )
            if author == principal or expected_digest != row["digest"]:
                raise AgencyDenied()
            approved = row["approval"]
            if approved is not None and row["reviewer"] != principal:
                raise AgencyDenied()
            if approved is None:
                approved = uuid4().hex
                db.execute(
                    "UPDATE agency_proposal SET approval=?, reviewer=?, reviewer_context=? WHERE proposal=?",
                    (approved, principal, json.dumps(context.to_wire()), proposal_id),
                )
            self._policy._audit(db, principal, context, Action.APPROVE, True)
            return ProposalReceipt(proposal_id, row["project_revision"], row["digest"], approved)
