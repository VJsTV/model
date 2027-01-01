"""Private, offline authorization for scoped agency reads and proposals."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import json
import os
from pathlib import Path
import sqlite3
import stat
from threading import RLock
from uuid import uuid4

from ..contracts import ContractError, Decision, GrantDecision, opaque_id, require_version
from ..rights import require_instant


class Role(StrEnum):
    ARTIST = "artist"
    MANAGER = "manager"
    CLIENT = "client"
    SPONSOR = "sponsor"
    REVIEWER = "reviewer"


class Purpose(StrEnum):
    TALENT = "talent"
    MATCHING = "matching"
    PARTNERSHIP = "partnership"
    PRIVACY = "privacy"


class Field(StrEnum):
    PORTFOLIO = "portfolio"
    FIT = "fit"
    AVAILABILITY = "availability"
    FEES = "fees"
    PREFERENCES = "preferences"
    CONTACT = "contact"
    BRIEF = "brief"


class Action(StrEnum):
    READ = "read"
    SHORTLIST = "shortlist"
    DRAFT = "draft"
    REVIEW = "review"
    APPROVE = "approve"
    EXPORT = "export"


_SAFE_FIELDS = frozenset({Field.PORTFOLIO, Field.FIT})
_ROLE_FIELDS = {
    Role.ARTIST: frozenset(Field),
    Role.MANAGER: frozenset(Field) - {Field.CONTACT},
    Role.CLIENT: _SAFE_FIELDS | {Field.BRIEF},
    Role.SPONSOR: _SAFE_FIELDS,
    Role.REVIEWER: frozenset(Field) - {Field.CONTACT},
}
_ROLE_ACTIONS = {
    Role.ARTIST: {Action.READ, Action.SHORTLIST, Action.DRAFT, Action.EXPORT},
    Role.MANAGER: {Action.READ, Action.SHORTLIST, Action.DRAFT, Action.REVIEW},
    Role.CLIENT: {Action.READ, Action.SHORTLIST, Action.DRAFT, Action.REVIEW},
    Role.SPONSOR: {Action.READ, Action.DRAFT, Action.REVIEW},
    Role.REVIEWER: {Action.READ, Action.REVIEW, Action.APPROVE},
}
_ROLE_PURPOSES = {
    Role.ARTIST: {Purpose.TALENT, Purpose.MATCHING, Purpose.PRIVACY},
    Role.MANAGER: {Purpose.TALENT, Purpose.MATCHING, Purpose.PARTNERSHIP},
    Role.CLIENT: {Purpose.MATCHING},
    Role.SPONSOR: {Purpose.PARTNERSHIP},
    Role.REVIEWER: set(Purpose),
}


def _instant(value: datetime) -> str:
    require_instant(value)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _ids(*values: str) -> None:
    for value in values:
        opaque_id(value, "agency identifier")


def _fields(fields: frozenset[Field]) -> None:
    if (
        not isinstance(fields, frozenset)
        or not fields
        or any(not isinstance(item, Field) for item in fields)
    ):
        raise ContractError("invalid agency field scope")


class AgencyDenied(PermissionError):
    def __init__(self) -> None:
        super().__init__("agency resource unavailable")


@dataclass(frozen=True, slots=True)
class AgencyContext:
    tenant_id: str
    actor_id: str
    subject_id: str
    project_id: str
    purpose: Purpose
    field_scope: frozenset[Field]
    expires_at: datetime
    policy_revision: str
    context_id: str

    def __post_init__(self) -> None:
        _ids(self.tenant_id, self.actor_id, self.subject_id, self.project_id, self.policy_revision,
             self.context_id)
        if not isinstance(self.purpose, Purpose):
            raise ContractError("invalid agency purpose")
        _fields(self.field_scope)
        _instant(self.expires_at)

    def to_wire(self) -> dict:
        return {
            "schema_version": "1",
            "tenant_id": self.tenant_id,
            "actor_id": self.actor_id,
            "subject_id": self.subject_id,
            "project_id": self.project_id,
            "purpose": self.purpose.value,
            "field_scope": sorted(self.field_scope),
            "expires_at": _instant(self.expires_at),
            "policy_revision": self.policy_revision,
            "context_id": self.context_id,
        }

    @classmethod
    def parse(cls, raw: Mapping) -> AgencyContext:
        keys = {
            "schema_version", "tenant_id", "actor_id", "subject_id", "project_id", "purpose",
            "field_scope", "expires_at", "policy_revision", "context_id",
        }
        if not isinstance(raw, Mapping) or raw.keys() != keys:
            raise ContractError("invalid agency context fields")
        require_version(raw["schema_version"])
        items = raw["field_scope"]
        if not isinstance(items, list) or not 1 <= len(items) <= len(Field):
            raise ContractError("invalid agency field list")
        try:
            fields = frozenset(Field(item) for item in items)
            if len(fields) != len(items):
                raise ValueError("duplicate field")
            return cls(
                raw["tenant_id"], raw["actor_id"], raw["subject_id"], raw["project_id"],
                Purpose(raw["purpose"]), fields, datetime.fromisoformat(raw["expires_at"]),
                raw["policy_revision"], raw["context_id"],
            )
        except (ValueError, TypeError):
            raise ContractError("invalid agency context") from None


@dataclass(frozen=True, slots=True)
class Scope:
    tenant_id: str
    project_id: str
    subject_id: str
    purpose: Purpose
    fields: frozenset[Field]
    starts_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        _ids(*self.key)
        _fields(self.fields)
        if not isinstance(self.purpose, Purpose) or _instant(self.starts_at) >= _instant(self.expires_at):
            raise ContractError("invalid agency consent window or purpose")

    @property
    def key(self) -> tuple[str, str, str]:
        return self.tenant_id, self.project_id, self.subject_id


@dataclass(frozen=True, slots=True)
class PrivateRecord:
    tenant_id: str
    project_id: str
    subject_id: str
    record_id: str
    values: tuple[tuple[Field, str], ...] = field(repr=False)

    def __post_init__(self) -> None:
        _ids(self.tenant_id, self.project_id, self.subject_id, self.record_id)
        if (
            not isinstance(self.values, tuple)
            or not self.values
            or any(
                not isinstance(item, tuple) or len(item) != 2 or not isinstance(item[0], Field)
                or not isinstance(item[1], str) or not 0 < len(item[1]) <= 16000
                for item in self.values
            )
            or len(dict(self.values)) != len(self.values)
        ):
            raise ContractError("invalid agency private record")


@dataclass(frozen=True, slots=True)
class RecordRef:
    """Cacheable coordinates for a projection. Carries no values or authority."""

    context: AgencyContext
    record_id: str
    project_revision: str

    def __post_init__(self) -> None:
        if not isinstance(self.context, AgencyContext):
            raise ContractError("invalid agency record reference")
        _ids(self.record_id, self.project_revision)


@dataclass(frozen=True, slots=True)
class AgencyPolicyHead:
    """Trusted checkpoint published separately from private database backups."""

    tenant_id: str
    revision: int
    snapshot_id: str

    def __post_init__(self):
        _ids(self.tenant_id, self.snapshot_id)
        if type(self.revision) is not int or not 1 <= self.revision < 2**53:
            raise ContractError("invalid agency policy revision")

    def to_wire(self) -> dict:
        return {"schema_version": "1", "tenant_id": self.tenant_id,
                "revision": self.revision, "snapshot_id": self.snapshot_id}

    @classmethod
    def parse(cls, raw: Mapping) -> AgencyPolicyHead:
        if not isinstance(raw, Mapping) or raw.keys() != {"schema_version", "tenant_id", "revision", "snapshot_id"}:
            raise ContractError("invalid agency policy checkpoint")
        require_version(raw["schema_version"])
        return cls(raw["tenant_id"], raw["revision"], raw["snapshot_id"])


_SQL = """
CREATE TABLE IF NOT EXISTS agency_epoch (
  tenant TEXT PRIMARY KEY, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS agency_epoch_head (
  tenant TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agency_epoch_guard (
  singleton INTEGER PRIMARY KEY CHECK (singleton=1)
);
CREATE TABLE IF NOT EXISTS agency_project (
  tenant TEXT, project TEXT, revision TEXT NOT NULL, PRIMARY KEY (tenant, project)
);
CREATE TABLE IF NOT EXISTS agency_member (
  tenant TEXT, project TEXT, actor TEXT, role TEXT NOT NULL, PRIMARY KEY (tenant, project, actor)
);
CREATE TABLE IF NOT EXISTS agency_subject (
  tenant TEXT, subject TEXT, owner TEXT NOT NULL, status TEXT NOT NULL,
  PRIMARY KEY (tenant, subject)
);
CREATE TABLE IF NOT EXISTS agency_consent (
  tenant TEXT, project TEXT, subject TEXT, purpose TEXT, owner TEXT NOT NULL,
  fields TEXT NOT NULL, starts TEXT NOT NULL, expires TEXT NOT NULL,
  PRIMARY KEY (tenant, project, subject, purpose)
);
CREATE TABLE IF NOT EXISTS agency_mandate (
  tenant TEXT, project TEXT, subject TEXT, purpose TEXT, actor TEXT, owner TEXT NOT NULL,
  fields TEXT NOT NULL, starts TEXT NOT NULL, expires TEXT NOT NULL,
  PRIMARY KEY (tenant, project, subject, purpose, actor)
);
CREATE TABLE IF NOT EXISTS agency_grant (
  tenant TEXT, project TEXT, subject TEXT, purpose TEXT, actor TEXT, action TEXT,
  fields TEXT NOT NULL, starts TEXT NOT NULL, expires TEXT NOT NULL,
  PRIMARY KEY (tenant, project, subject, purpose, actor, action)
);
CREATE TABLE IF NOT EXISTS agency_record (
  tenant TEXT, project TEXT, subject TEXT, record TEXT, field TEXT, value TEXT NOT NULL,
  PRIMARY KEY (tenant, project, subject, record, field)
);
CREATE TABLE IF NOT EXISTS agency_consent_history (
  sequence INTEGER PRIMARY KEY, tenant TEXT, project TEXT, subject TEXT, purpose TEXT,
  actor TEXT, delegate TEXT, event TEXT, fields TEXT, starts TEXT, expires TEXT, recorded TEXT
);
CREATE TABLE IF NOT EXISTS agency_audit (
  sequence INTEGER PRIMARY KEY, tenant TEXT, actor TEXT, project TEXT,
  action TEXT, result TEXT, policy_revision TEXT
);
"""


def _private_database(path: str | Path) -> str | Path:
    if path == ":memory:":
        return path
    path = Path(path)
    parent = path.parent.stat()
    if parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) & 0o077:
        raise ContractError("agency database requires an owner-only directory")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise ContractError("agency database requires an owner-only regular file")
    finally:
        os.close(fd)
    return path


class AgencyPolicy:
    """Server-side authority. Provisioning methods belong to the trusted host."""

    def __init__(
        self, path: str | Path = ":memory:", *, clock: Callable[[], datetime] | None = None,
        current_head: Callable[[str], AgencyPolicyHead | None] | None = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = RLock()
        self._contexts: dict[str, tuple[AgencyContext, Action]] = {}
        self._current_head = current_head
        self._db = sqlite3.connect(_private_database(path), isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA temp_store=MEMORY")
        try:
            self._db.executescript(_SQL)
            with self._transaction() as db:
                if current_head is not None:
                    db.execute("INSERT OR IGNORE INTO agency_epoch_guard VALUES (1)")
                elif db.execute("SELECT 1 FROM agency_epoch_guard").fetchone():
                    raise ContractError("agency database requires its current policy authority")
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.commit()
            finally:
                if self._db.in_transaction:
                    self._db.rollback()

    @staticmethod
    def _bump(db: sqlite3.Connection, tenant: str) -> None:
        db.execute(
            "INSERT INTO agency_epoch VALUES (?, 1) ON CONFLICT(tenant) "
            "DO UPDATE SET revision = revision + 1", (tenant,),
        )
        db.execute(
            "INSERT INTO agency_epoch_head VALUES (?, ?) ON CONFLICT(tenant) "
            "DO UPDATE SET snapshot_id=excluded.snapshot_id", (tenant, uuid4().hex),
        )

    @staticmethod
    def _policy_head(db, tenant: str) -> AgencyPolicyHead | None:
        row = db.execute(
            "SELECT revision, snapshot_id FROM agency_epoch JOIN agency_epoch_head USING(tenant) WHERE tenant=?",
            (tenant,),
        ).fetchone()
        return AgencyPolicyHead(tenant, row["revision"], row["snapshot_id"]) if row else None

    def checkpoint(self, tenant: str) -> AgencyPolicyHead | None:
        """Read the local head for trusted publication after an authorized change."""
        _ids(tenant)
        with self._transaction() as db:
            return self._policy_head(db, tenant)

    def _current(self, db, tenant: str) -> bool:
        if self._current_head is None:
            return True
        local = self._policy_head(db, tenant)
        try:
            live = self._current_head(tenant)
        except Exception:
            return False
        return isinstance(live, AgencyPolicyHead) and local == live

    @staticmethod
    def _epoch(db: sqlite3.Connection, tenant: str) -> str | None:
        row = db.execute("SELECT revision FROM agency_epoch WHERE tenant = ?", (tenant,)).fetchone()
        return str(row[0]) if row else None

    def provision_project(self, tenant: str, project: str, revision: str) -> None:
        _ids(tenant, project, revision)
        with self._transaction() as db:
            db.execute("INSERT OR REPLACE INTO agency_project VALUES (?, ?, ?)", (tenant, project, revision))
            self._bump(db, tenant)

    def provision_member(self, tenant: str, project: str, actor: str, role: Role | None) -> None:
        _ids(tenant, project, actor)
        with self._transaction() as db:
            if role is None:
                db.execute(
                    "DELETE FROM agency_member WHERE tenant=? AND project=? AND actor=?",
                    (tenant, project, actor),
                )
                for table in ("agency_grant", "agency_mandate"):
                    db.execute(
                        f"DELETE FROM {table} WHERE tenant=? AND project=? AND actor=?",
                        (tenant, project, actor),
                    )
            elif isinstance(role, Role):
                current = db.execute(
                    "SELECT role FROM agency_member WHERE tenant=? AND project=? AND actor=?",
                    (tenant, project, actor),
                ).fetchone()
                if current is None or current["role"] != role:
                    # A different role cannot inherit earlier action or representation authority.
                    db.execute(
                        "DELETE FROM agency_grant WHERE tenant=? AND project=? AND actor=?",
                        (tenant, project, actor),
                    )
                    db.execute(
                        "DELETE FROM agency_mandate WHERE tenant=? AND project=? AND actor=?",
                        (tenant, project, actor),
                    )
                db.execute("INSERT OR REPLACE INTO agency_member VALUES (?, ?, ?, ?)", (tenant, project, actor, role))
            else:
                raise ContractError("invalid role")
            self._bump(db, tenant)

    def admit_verified_subject(self, tenant: str, subject: str, owner: str) -> None:
        """Bootstrap an independently verified subject through trusted setup."""
        _ids(tenant, subject, owner)
        with self._transaction() as db:
            current = self._subject(db, tenant, subject)
            if current is not None:
                raise ContractError("subject requires the reviewed governance workflow")
            db.execute("INSERT INTO agency_subject VALUES (?, ?, ?, 'verified')", (tenant, subject, owner))
            self._bump(db, tenant)

    @staticmethod
    def _subject(db, tenant, subject):
        return db.execute(
            "SELECT owner, status FROM agency_subject WHERE tenant=? AND subject=?", (tenant, subject)
        ).fetchone()

    @staticmethod
    def _scope_values(scope: Scope) -> tuple:
        return json.dumps(sorted(scope.fields)), _instant(scope.starts_at), _instant(scope.expires_at)

    @staticmethod
    def _write_consent(db, scope: Scope, owner: str) -> None:
        db.execute(
            "INSERT OR REPLACE INTO agency_consent VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (*scope.key, scope.purpose, owner, *AgencyPolicy._scope_values(scope)),
        )

    @staticmethod
    def _write_mandate(db, scope: Scope, owner: str, actor: str) -> None:
        db.execute(
            "INSERT OR REPLACE INTO agency_mandate VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*scope.key, scope.purpose, actor, owner, *AgencyPolicy._scope_values(scope)),
        )

    def _require_owner(self, db, scope: Scope, principal: str):
        if not self._current(db, scope.tenant_id):
            raise AgencyDenied()
        subject = AgencyPolicy._subject(db, scope.tenant_id, scope.subject_id)
        if subject is None or subject["owner"] != principal or subject["status"] != "verified":
            raise AgencyDenied()

    def _record_consent(self, db, principal, scope, event, delegate=None):
        db.execute(
            "INSERT INTO agency_consent_history "
            "(tenant, project, subject, purpose, actor, delegate, event, fields, starts, expires, recorded) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*scope.key, scope.purpose, principal, delegate, event, *self._scope_values(scope),
             _instant(self._clock())),
        )

    def consent(self, principal: str, scope: Scope) -> None:
        _ids(principal)
        with self._transaction() as db:
            self._require_owner(db, scope, principal)
            self._write_consent(db, scope, principal)
            self._record_consent(db, principal, scope, "consented")
            self._bump(db, scope.tenant_id)

    def delegate(self, principal: str, actor: str, scope: Scope) -> None:
        _ids(principal, actor)
        with self._transaction() as db:
            self._require_owner(db, scope, principal)
            role = db.execute(
                "SELECT role FROM agency_member WHERE tenant=? AND project=? AND actor=?",
                (scope.tenant_id, scope.project_id, actor),
            ).fetchone()
            if role is None or role["role"] != Role.MANAGER or principal == actor:
                raise AgencyDenied()
            self._write_mandate(db, scope, principal, actor)
            self._record_consent(db, principal, scope, "delegated", actor)
            self._bump(db, scope.tenant_id)

    def provision_grant(self, actor: str, scope: Scope, action: Action) -> None:
        """Configure one explicit project, subject, purpose, action and field grant."""
        _ids(actor)
        if not isinstance(action, Action):
            raise ContractError("invalid agency action")
        with self._transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO agency_grant VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*scope.key, scope.purpose, actor, action, *self._scope_values(scope)),
            )
            self._bump(db, scope.tenant_id)

    def revoke(self, principal: str, scope: Scope, *, delegate: str | None = None) -> None:
        """Withdraw a purpose entirely or remove a manager mandate for that purpose."""
        _ids(principal)
        with self._transaction() as db:
            self._require_owner(db, scope, principal)
            params = (*scope.key, scope.purpose)
            if delegate is None:
                db.execute(
                    "DELETE FROM agency_consent WHERE tenant=? AND project=? AND subject=? AND purpose=?",
                    params,
                )
                db.execute(
                    "DELETE FROM agency_mandate WHERE tenant=? AND project=? AND subject=? AND purpose=?",
                    params,
                )
                db.execute(
                    "DELETE FROM agency_grant WHERE tenant=? AND project=? AND subject=? AND purpose=?",
                    params,
                )
            else:
                _ids(delegate)
                for table in ("agency_mandate", "agency_grant"):
                    db.execute(
                        f"DELETE FROM {table} WHERE tenant=? AND project=? AND subject=? AND purpose=? AND actor=?",
                        (*params, delegate),
                    )
            self._record_consent(db, principal, scope, "revoked" if delegate else "withdrawn", delegate)
            self._bump(db, scope.tenant_id)

    def store_private(self, record: PrivateRecord) -> None:
        """Ingest into the trusted private store. The public index has no agency adapter."""
        key = (record.tenant_id, record.project_id, record.subject_id, record.record_id)
        with self._transaction() as db:
            db.execute(
                "DELETE FROM agency_record WHERE tenant=? AND project=? AND subject=? AND record=?", key,
            )
            db.executemany("INSERT INTO agency_record VALUES (?, ?, ?, ?, ?, ?)", (
                (*key, name, value) for name, value in record.values
            ))
            self._bump(db, record.tenant_id)

    @staticmethod
    def _active(row, fields, now, owner=None) -> bool:
        return (
            row is not None and row["starts"] <= now < row["expires"]
            and fields <= set(json.loads(row["fields"]))
            and (owner is None or row["owner"] == owner)
        )

    def issue_context(
        self, principal: str, tenant: str, project: str, subject: str, purpose: Purpose,
        fields: frozenset[Field], expires_at: datetime, *, action: Action,
    ) -> AgencyContext:
        """Mint from a trusted identity and verify that the requested scope currently exists."""
        _ids(principal, tenant, project, subject)
        with self._transaction() as db:
            clock = self._clock()
            now = _instant(clock)
            expiry = _instant(expires_at)
            if not now < expiry <= _instant(clock + timedelta(minutes=15)):
                raise AgencyDenied()
            self._contexts = {
                key: value for key, value in self._contexts.items() if _instant(value[0].expires_at) > now
            }
            if len(self._contexts) >= 10000:
                raise AgencyDenied()
            context = AgencyContext(
                tenant, principal, subject, project, purpose, fields, expires_at,
                self._epoch(db, tenant) or "unissued", uuid4().hex,
            )
            self._contexts[context.context_id] = (context, action)
            if self._authorize(db, principal, context, action, now) is None:
                del self._contexts[context.context_id]
                raise AgencyDenied()
            return context

    def _authorize(self, db, principal, context: AgencyContext, action: Action, now: str):
        if not isinstance(context, AgencyContext) or not isinstance(action, Action):
            return None
        tenant, project, subject = context.tenant_id, context.project_id, context.subject_id
        if (
            principal != context.actor_id or now >= _instant(context.expires_at)
            or self._contexts.get(context.context_id) != (context, action)
            or self._epoch(db, tenant) != context.policy_revision
            or not self._current(db, tenant)
        ):
            return None
        project_row = db.execute(
            "SELECT revision FROM agency_project WHERE tenant=? AND project=?", (tenant, project)
        ).fetchone()
        member = db.execute(
            "SELECT role FROM agency_member WHERE tenant=? AND project=? AND actor=?",
            (tenant, project, principal),
        ).fetchone()
        subject_row = self._subject(db, tenant, subject)
        if project_row is None or member is None or subject_row is None or subject_row["status"] != "verified":
            return None
        role, owner = Role(member["role"]), subject_row["owner"]
        fields, purpose = context.field_scope, context.purpose
        if (
            action not in _ROLE_ACTIONS[role] or purpose not in _ROLE_PURPOSES[role]
            or not fields <= _ROLE_FIELDS[role] or (role == Role.ARTIST and principal != owner)
            or (action == Action.EXPORT and purpose != Purpose.PRIVACY)
            or (purpose == Purpose.PRIVACY and Field.BRIEF in fields)
            or (Field.CONTACT in fields and purpose != Purpose.PRIVACY)
        ):
            return None
        key = (tenant, project, subject, purpose)
        grant = db.execute(
            "SELECT * FROM agency_grant WHERE tenant=? AND project=? AND subject=? "
            "AND purpose=? AND actor=? AND action=?", (*key, principal, action),
        ).fetchone()
        consent = db.execute(
            "SELECT * FROM agency_consent WHERE tenant=? AND project=? AND subject=? AND purpose=?", key,
        ).fetchone()
        if not self._active(grant, fields, now) or not self._active(consent, fields, now, owner):
            return None
        if role == Role.MANAGER:
            mandate = db.execute(
                "SELECT * FROM agency_mandate WHERE tenant=? AND project=? AND subject=? AND purpose=? AND actor=?",
                (*key, principal),
            ).fetchone()
            if not self._active(mandate, fields, now, owner):
                return None
        return project_row["revision"] if self._current(db, tenant) else None

    @staticmethod
    def _audit(db, principal, context, action, allowed):
        db.execute(
            "INSERT INTO agency_audit (tenant, actor, project, action, result, policy_revision) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (context.tenant_id, principal, context.project_id, action,
             "ALLOW" if allowed else "DENY", context.policy_revision),
        )

    def authorize(self, principal: str, context: AgencyContext, action: Action) -> GrantDecision:
        _ids(principal)
        if not isinstance(context, AgencyContext) or not isinstance(action, Action):
            return GrantDecision(Decision.DENY, "agency resource unavailable")
        with self._transaction() as db:
            allowed = self._authorize(db, principal, context, action, _instant(self._clock())) is not None
            self._audit(db, principal, context, action, allowed)
        if allowed:
            return GrantDecision(Decision.ALLOW, "current agency scope", context.policy_revision)
        return GrantDecision(Decision.DENY, "agency resource unavailable")

    @staticmethod
    def _project_values(db, context: AgencyContext, record_id: str) -> dict[Field, str]:
        fields = sorted(context.field_scope)
        placeholders = ", ".join("?" for _ in fields)
        rows = db.execute(
            "SELECT field, value FROM agency_record WHERE tenant=? AND project=? AND subject=? "
            f"AND record=? AND field IN ({placeholders}) ORDER BY field",
            (context.tenant_id, context.project_id, context.subject_id, record_id, *fields),
        )
        return {Field(row["field"]): row["value"] for row in rows}

    def _access(self, principal, context, record_id, action, reference=None):
        _ids(principal, record_id)
        if not isinstance(context, AgencyContext):
            raise AgencyDenied()
        with self._transaction() as db:
            revision = self._authorize(db, principal, context, action, _instant(self._clock()))
            values = {}
            if revision is not None and (reference is None or reference.project_revision == revision):
                values = self._project_values(db, context, record_id)
                if self._authorize(db, principal, context, action, _instant(self._clock())) != revision:
                    values = {}
            allowed = bool(values)
            self._audit(db, principal, context, action, allowed)
        if not allowed:
            raise AgencyDenied()
        return RecordRef(context, record_id, revision), values

    def search(self, principal: str, context: AgencyContext, *, limit: int = 25) -> tuple[str, ...]:
        """List opaque candidates inside one authorized project and creator scope."""
        _ids(principal)
        if not isinstance(context, AgencyContext) or type(limit) is not int or not 1 <= limit <= 100:
            raise ContractError("invalid private candidate search")
        with self._transaction() as db:
            revision = self._authorize(db, principal, context, Action.SHORTLIST, _instant(self._clock()))
            matches = ()
            if revision is not None:
                fields = sorted(context.field_scope)
                placeholders = ", ".join("?" for _ in fields)
                rows = db.execute(
                    "SELECT record FROM agency_record WHERE tenant=? AND project=? AND subject=? "
                    f"AND field IN ({placeholders}) GROUP BY record HAVING COUNT(*)=? "
                    "ORDER BY record LIMIT ?",
                    (context.tenant_id, context.project_id, context.subject_id, *fields, len(fields), limit),
                )
                matches = tuple(row["record"] for row in rows)
            allowed = revision is not None and self._authorize(
                db, principal, context, Action.SHORTLIST, _instant(self._clock()),
            ) == revision
            self._audit(db, principal, context, Action.SHORTLIST, allowed)
        if not allowed:
            raise AgencyDenied()
        return matches

    def read(self, principal: str, context: AgencyContext, record_id: str) -> dict[Field, str]:
        return self._access(principal, context, record_id, Action.READ)[1]

    def cache_ref(self, principal: str, context: AgencyContext, record_id: str) -> RecordRef:
        return self._access(principal, context, record_id, Action.READ)[0]

    def reopen(self, principal: str, reference: RecordRef) -> dict[Field, str]:
        """Resolve cache/backup references against live policy and current private rows."""
        return self._access(
            principal, reference.context, reference.record_id, Action.READ, reference=reference,
        )[1]

    def export(self, principal: str, context: AgencyContext, record_id: str) -> dict[Field, str]:
        """Return a subject-owned scoped projection to the trusted local caller."""
        return self._access(principal, context, record_id, Action.EXPORT)[1]
