"""Offline verified creator intake, disputes and reviewed private corrections."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import json
from uuid import uuid4

from .policy import Action, AgencyContext, AgencyDenied, AgencyPolicy, Field, _ids, _instant
from ..contracts import ContractError


class CreatorKind(StrEnum):
    ARTIST = "artist"
    STUDIO = "studio"


class ClaimStatus(StrEnum):
    PENDING = "pending"
    SUPPORTED = "supported"
    REJECTED = "rejected"
    ACCEPTED = "accepted"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class Claim:
    claim_id: str
    tenant_id: str
    subject_id: str
    claimant_id: str
    kind: CreatorKind
    evidence_ref: str
    status: ClaimStatus

    def to_wire(self) -> dict:
        return {
            "schema_version": "1",
            "claim_id": self.claim_id,
            "tenant_id": self.tenant_id,
            "subject_id": self.subject_id,
            "claimant_id": self.claimant_id,
            "kind": self.kind.value,
            "evidence_ref": self.evidence_ref,
            "status": self.status.value,
        }


@dataclass(frozen=True, slots=True)
class CorrectionReview:
    case_id: str
    record_id: str
    field_name: Field
    current_value: str = field(repr=False)
    proposed_value: str = field(repr=False)


_SQL = (
    """
    CREATE TABLE IF NOT EXISTS agency_moderator (
      tenant TEXT, actor TEXT, PRIMARY KEY (tenant, actor)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agency_invitation (
      tenant TEXT, subject TEXT, claimant TEXT, kind TEXT NOT NULL,
      PRIMARY KEY (tenant, subject, claimant)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agency_creator_kind (
      tenant TEXT, subject TEXT, kind TEXT NOT NULL, PRIMARY KEY (tenant, subject)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agency_claim (
      claim TEXT PRIMARY KEY, tenant TEXT NOT NULL, subject TEXT NOT NULL,
      claimant TEXT NOT NULL, kind TEXT NOT NULL, proof TEXT NOT NULL,
      status TEXT NOT NULL, assessor TEXT, assessment TEXT,
      UNIQUE (tenant, subject, claimant, proof)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agency_moderation_event (
      sequence INTEGER PRIMARY KEY, tenant TEXT, subject TEXT, actor TEXT,
      kind TEXT, case_ref TEXT, evidence_ref TEXT, recorded TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agency_correction (
      ticket TEXT PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL,
      subject TEXT NOT NULL, purpose TEXT NOT NULL, author_context TEXT NOT NULL,
      record TEXT NOT NULL, field TEXT NOT NULL, proposed TEXT NOT NULL,
      status TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agency_retired_record (
      tenant TEXT, project TEXT, subject TEXT, record TEXT, field TEXT, value TEXT NOT NULL,
      retirement TEXT NOT NULL,
      PRIMARY KEY (tenant, project, subject, record, field, retirement)
    )
    """,
)


class CreatorGovernance:
    def __init__(self, policy: AgencyPolicy):
        self._policy = policy
        with policy._transaction() as db:
            for statement in _SQL:
                db.execute(statement)

    def provision_moderator(self, tenant: str, actor: str, *, enabled: bool = True) -> None:
        """Trusted control plane installs tenant-local human reviewers."""
        _ids(tenant, actor)
        with self._policy._transaction() as db:
            if enabled:
                db.execute("INSERT OR IGNORE INTO agency_moderator VALUES (?, ?)", (tenant, actor))
            else:
                db.execute("DELETE FROM agency_moderator WHERE tenant=? AND actor=?", (tenant, actor))
            self._policy._bump(db, tenant)

    def invite(self, tenant: str, subject: str, claimant: str, kind: CreatorKind) -> None:
        """Trusted enrollment intake selects an allowed account and canonical subject."""
        _ids(tenant, subject, claimant)
        if not isinstance(kind, CreatorKind):
            raise ContractError("invalid creator kind")
        with self._policy._transaction() as db:
            db.execute("INSERT OR IGNORE INTO agency_creator_kind VALUES (?, ?, ?)", (tenant, subject, kind))
            chosen = db.execute(
                "SELECT kind FROM agency_creator_kind WHERE tenant=? AND subject=?", (tenant, subject)
            ).fetchone()
            if chosen["kind"] != kind:
                raise ContractError("creator kind differs from enrollment")
            inserted = db.execute("INSERT OR IGNORE INTO agency_invitation VALUES (?, ?, ?, ?)",
                                  (tenant, subject, claimant, kind))
            if inserted.rowcount:
                self._policy._bump(db, tenant)

    def _moderator(self, db, tenant, principal):
        if not self._policy._current(db, tenant) or db.execute(
            "SELECT 1 FROM agency_moderator WHERE tenant=? AND actor=?", (tenant, principal)
        ).fetchone() is None:
            raise AgencyDenied()

    def _event(self, db, tenant, subject, principal, kind, case_ref, evidence_ref):
        db.execute(
            "INSERT INTO agency_moderation_event "
            "(tenant, subject, actor, kind, case_ref, evidence_ref, recorded) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (tenant, subject, principal, kind, case_ref, evidence_ref, _instant(self._policy._clock())),
        )

    @staticmethod
    def _claim(row) -> Claim:
        return Claim(row["claim"], row["tenant"], row["subject"], row["claimant"],
                     CreatorKind(row["kind"]), row["proof"], ClaimStatus(row["status"]))

    def submit_claim(self, principal: str, tenant: str, subject: str, evidence_ref: str) -> Claim:
        """Enter or appeal through a new independently inspectable proof reference."""
        _ids(principal, tenant, subject, evidence_ref)
        with self._policy._transaction() as db:
            if not self._policy._current(db, tenant):
                raise AgencyDenied()
            invite = db.execute(
                "SELECT kind FROM agency_invitation WHERE tenant=? AND subject=? AND claimant=?",
                (tenant, subject, principal),
            ).fetchone()
            if invite is None:
                raise AgencyDenied()
            previous = db.execute(
                "SELECT * FROM agency_claim WHERE tenant=? AND subject=? AND claimant=? AND proof=?",
                (tenant, subject, principal, evidence_ref),
            ).fetchone()
            if previous is not None:
                return self._claim(previous)
            active = db.execute(
                "SELECT 1 FROM agency_claim WHERE tenant=? AND subject=? AND claimant=? AND status IN (?, ?)",
                (tenant, subject, principal, ClaimStatus.PENDING, ClaimStatus.SUPPORTED),
            ).fetchone()
            if active is not None:
                raise AgencyDenied()
            claim_id = uuid4().hex
            db.execute(
                "INSERT INTO agency_claim (claim, tenant, subject, claimant, kind, proof, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (claim_id, tenant, subject, principal, invite["kind"], evidence_ref, ClaimStatus.PENDING),
            )
            self._event(db, tenant, subject, principal, "claim_submitted", claim_id, evidence_ref)
            return Claim(claim_id, tenant, subject, principal, CreatorKind(invite["kind"]),
                         evidence_ref, ClaimStatus.PENDING)

    def pending_claims(self, principal: str, tenant: str) -> tuple[Claim, ...]:
        _ids(principal, tenant)
        with self._policy._transaction() as db:
            self._moderator(db, tenant, principal)
            rows = db.execute(
                "SELECT * FROM agency_claim WHERE tenant=? AND claimant<>? AND status IN (?, ?) ORDER BY rowid",
                (tenant, principal, ClaimStatus.PENDING, ClaimStatus.SUPPORTED),
            )
            claims = tuple(self._claim(row) for row in rows)
            self._moderator(db, tenant, principal)
            return claims

    @staticmethod
    def _find_claim(db, tenant, claim_id):
        row = db.execute("SELECT * FROM agency_claim WHERE claim=? AND tenant=?", (claim_id, tenant)).fetchone()
        if row is None:
            raise AgencyDenied()
        return row

    def assess(
        self, principal: str, tenant: str, claim_id: str, assessment_ref: str, *, supported: bool,
    ) -> Claim:
        """Record a human's evidence assessment after inspecting the private proof."""
        _ids(principal, tenant, claim_id, assessment_ref)
        if type(supported) is not bool:
            raise ContractError("invalid review disposition")
        with self._policy._transaction() as db:
            self._moderator(db, tenant, principal)
            row = self._find_claim(db, tenant, claim_id)
            subject = row["subject"]
            owner = self._policy._subject(db, tenant, subject)
            interested = db.execute(
                "SELECT 1 FROM agency_claim WHERE tenant=? AND subject=? AND claimant=? "
                "AND status IN (?, ?, ?)",
                (tenant, subject, principal, ClaimStatus.PENDING, ClaimStatus.SUPPORTED, ClaimStatus.ACCEPTED),
            ).fetchone()
            if row["status"] != ClaimStatus.PENDING or interested or (owner and owner["owner"] == principal):
                raise AgencyDenied()
            status = ClaimStatus.SUPPORTED if supported else ClaimStatus.REJECTED
            db.execute(
                "UPDATE agency_claim SET status=?, assessor=?, assessment=? WHERE claim=?",
                (status, principal, assessment_ref, claim_id),
            )
            if supported and owner is not None and owner["owner"] != row["claimant"] and owner["status"] == "verified":
                db.execute("UPDATE agency_subject SET status='disputed' WHERE tenant=? AND subject=?", (tenant, subject))
                self._policy._bump(db, tenant)
            self._event(db, tenant, subject, principal, "claim_" + status, claim_id, assessment_ref)
            return self._claim(self._find_claim(db, tenant, claim_id))

    @staticmethod
    def _clear_authority(db, tenant, subject):
        for table in ("agency_consent", "agency_mandate", "agency_grant"):
            db.execute(f"DELETE FROM {table} WHERE tenant=? AND subject=?", (tenant, subject))

    def resolve(self, principal: str, tenant: str, claim_id: str, resolution_ref: str) -> Claim:
        """Adjudicate reviewed claims with an independent moderator and a reason reference."""
        _ids(principal, tenant, claim_id, resolution_ref)
        with self._policy._transaction() as db:
            self._moderator(db, tenant, principal)
            row = self._find_claim(db, tenant, claim_id)
            subject, claimant = row["subject"], row["claimant"]
            if row["status"] != ClaimStatus.SUPPORTED or principal in (row["assessor"], claimant):
                raise AgencyDenied()
            competitors = db.execute(
                "SELECT claimant, status FROM agency_claim WHERE tenant=? AND subject=? AND claim<>? "
                "AND status IN (?, ?, ?)",
                (tenant, subject, claim_id, ClaimStatus.PENDING, ClaimStatus.SUPPORTED, ClaimStatus.ACCEPTED),
            ).fetchall()
            current = self._policy._subject(db, tenant, subject)
            if any(other["status"] == ClaimStatus.PENDING or other["claimant"] == principal
                   for other in competitors) or (current is not None and current["owner"] == principal):
                raise AgencyDenied()
            if current is not None and (current["owner"] != claimant or current["status"] != "verified"):
                self._clear_authority(db, tenant, subject)
            if current is not None and current["owner"] != claimant:
                # Preserve prior-owner material for restricted retention. No projection can query it.
                db.execute(
                    "INSERT INTO agency_retired_record SELECT *, ? FROM agency_record WHERE tenant=? AND subject=?",
                    (claim_id, tenant, subject),
                )
                db.execute("DELETE FROM agency_record WHERE tenant=? AND subject=?", (tenant, subject))
            db.execute(
                "INSERT OR REPLACE INTO agency_subject VALUES (?, ?, ?, 'verified')", (tenant, subject, claimant)
            )
            db.execute(
                "UPDATE agency_claim SET status=? WHERE tenant=? AND subject=? AND status IN (?, ?)",
                (ClaimStatus.CLOSED, tenant, subject, ClaimStatus.ACCEPTED, ClaimStatus.SUPPORTED),
            )
            db.execute("UPDATE agency_claim SET status=? WHERE claim=?", (ClaimStatus.ACCEPTED, claim_id))
            self._event(db, tenant, subject, principal, "claim_resolved", claim_id, resolution_ref)
            self._policy._bump(db, tenant)
            return self._claim(self._find_claim(db, tenant, claim_id))

    def withdraw(self, principal: str, tenant: str, subject: str, withdrawal_ref: str) -> None:
        _ids(principal, tenant, subject, withdrawal_ref)
        with self._policy._transaction() as db:
            if not self._policy._current(db, tenant):
                raise AgencyDenied()
            current = self._policy._subject(db, tenant, subject)
            if current is None or current["owner"] != principal:
                raise AgencyDenied()
            if current["status"] == "withdrawn":
                return
            db.execute("UPDATE agency_subject SET status='withdrawn' WHERE tenant=? AND subject=?", (tenant, subject))
            db.execute(
                "UPDATE agency_claim SET status=? WHERE tenant=? AND subject=? AND status IN (?, ?, ?)",
                (ClaimStatus.CLOSED, tenant, subject, ClaimStatus.PENDING, ClaimStatus.SUPPORTED, ClaimStatus.ACCEPTED),
            )
            self._clear_authority(db, tenant, subject)
            self._event(db, tenant, subject, principal, "subject_withdrawn", withdrawal_ref, None)
            self._policy._bump(db, tenant)

    def request_correction(
        self, principal: str, context: AgencyContext, record_id: str, field_name: Field, proposed: str,
    ) -> str:
        _ids(principal, record_id)
        if (
            not isinstance(context, AgencyContext) or not isinstance(field_name, Field)
            or not isinstance(proposed, str) or not 0 < len(proposed) <= 16000
        ):
            raise ContractError("invalid private correction")
        if field_name is Field.CONTACT or context.field_scope != {field_name}:
            raise AgencyDenied()
        with self._policy._transaction() as db:
            now = _instant(self._policy._clock())
            if self._policy._authorize(db, principal, context, Action.READ, now) is None:
                raise AgencyDenied()
            owner = self._policy._subject(db, context.tenant_id, context.subject_id)
            if owner["owner"] != principal or field_name not in self._policy._project_values(db, context, record_id):
                raise AgencyDenied()
            ticket = uuid4().hex
            db.execute(
                "INSERT INTO agency_correction VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
                (ticket, context.tenant_id, context.project_id, context.subject_id, context.purpose,
                 json.dumps(context.to_wire()), record_id, field_name, proposed),
            )
            self._event(db, context.tenant_id, context.subject_id, principal, "correction_requested", ticket, None)
            return ticket

    def _check_correction(self, db, principal, context, ticket, action):
        self._moderator(db, context.tenant_id, principal)
        now = _instant(self._policy._clock())
        if self._policy._authorize(db, principal, context, action, now) is None:
            raise AgencyDenied()
        row = db.execute(
            "SELECT * FROM agency_correction WHERE ticket=? AND tenant=? AND project=? AND subject=? "
            "AND purpose=? AND status='pending'",
            (ticket, context.tenant_id, context.project_id, context.subject_id, context.purpose),
        ).fetchone()
        if row is None or Field(row["field"]) not in context.field_scope:
            raise AgencyDenied()
        author = AgencyContext.parse(json.loads(row["author_context"]))
        if author.actor_id == principal or self._policy._authorize(db, author.actor_id, author, Action.READ, now) is None:
            raise AgencyDenied()
        return row, author

    def pending_corrections(self, principal: str, context: AgencyContext) -> tuple[str, ...]:
        _ids(principal)
        if not isinstance(context, AgencyContext):
            raise AgencyDenied()
        with self._policy._transaction() as db:
            self._moderator(db, context.tenant_id, principal)
            if self._policy._authorize(db, principal, context, Action.REVIEW, _instant(self._policy._clock())) is None:
                raise AgencyDenied()
            pending = db.execute(
                "SELECT ticket FROM agency_correction WHERE tenant=? AND project=? AND subject=? "
                "AND purpose=? AND status='pending' ORDER BY rowid",
                (context.tenant_id, context.project_id, context.subject_id, context.purpose),
            ).fetchall()
            visible = []
            for item in pending:
                try:
                    self._check_correction(db, principal, context, item["ticket"], Action.REVIEW)
                except AgencyDenied:
                    continue
                visible.append(item["ticket"])
            return tuple(visible)

    def review_correction(self, principal: str, context: AgencyContext, ticket: str) -> CorrectionReview:
        _ids(principal, ticket)
        if not isinstance(context, AgencyContext):
            raise AgencyDenied()
        with self._policy._transaction() as db:
            row, author = self._check_correction(db, principal, context, ticket, Action.REVIEW)
            name = Field(row["field"])
            values = self._policy._project_values(db, author, row["record"])
            self._check_correction(db, principal, context, ticket, Action.REVIEW)
            return CorrectionReview(ticket, row["record"], name, values[name], row["proposed"])

    def decide_correction(
        self, principal: str, context: AgencyContext, ticket: str, decision_ref: str, *, accept: bool,
    ) -> None:
        _ids(principal, ticket, decision_ref)
        if not isinstance(context, AgencyContext) or type(accept) is not bool:
            raise ContractError("invalid correction decision")
        with self._policy._transaction() as db:
            row, _ = self._check_correction(db, principal, context, ticket, Action.APPROVE)
            status = "accepted" if accept else "rejected"
            if accept:
                db.execute(
                    "UPDATE agency_record SET value=? WHERE tenant=? AND project=? AND subject=? "
                    "AND record=? AND field=?",
                    (row["proposed"], row["tenant"], row["project"], row["subject"], row["record"], row["field"]),
                )
                self._policy._bump(db, context.tenant_id)
            db.execute("UPDATE agency_correction SET status=?, proposed='' WHERE ticket=?", (status, ticket))
            self._event(db, context.tenant_id, context.subject_id, principal, "correction_" + status, ticket, decision_ref)
