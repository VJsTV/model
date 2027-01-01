"""Incremental private research corpus with current admission at read time."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat

from .contracts import ContractError, EvidenceRef, Visibility, opaque_id
from .drive import (
    AdmissionRegister, FactState, ResearchRecord, ResearchState, RevisionContent, RevisionSource,
    RightsState, TestState,
)
from .index import literal_fts_phrase
from .memory.revocation import Revocation, RevocationCheckpoint, RevocationLog
from .research_documents import DocumentError, MAX_DOCUMENT_BYTES, ParsedDocument, parse_document, search_key

_RECHECK_REASONS = {"checksum_mismatch", "contradictory_claims", "revision_checksum_changed"}
_SEARCH_FORMAT = 2
INDUSTRY_DOMAINS = (
    "artists-studios", "projects-festivals", "production-techniques", "advertising-sponsorship",
    "representation-commerce", "broadcast", "international-markets",
)


class ImportInterrupted(RuntimeError):
    """The last refresh did not verify a complete usable snapshot."""


def _metadata(record: ResearchRecord) -> str:
    return json.dumps(record.to_manifest(), sort_keys=True, separators=(",", ":"))


def _open_private_index(path: str | Path) -> sqlite3.Connection:
    if path == ":memory:":
        return sqlite3.connect(path)
    target = Path(path).absolute()
    directory = target.parent.stat()
    if (target.suffix != ".sqlite3" or not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.getuid() or directory.st_mode & 0o077):
        raise ContractError("use a .sqlite3 file in a private local directory")
    fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ContractError("research index requires a user-owned private file")
    finally:
        os.close(fd)
    return sqlite3.connect(target)


class ResearchCorpus:
    """One host-authorized purpose and access class per corpus connection."""

    def __init__(self, register: AdmissionRegister, *, purpose: str,
                 authorized: Callable[[ResearchRecord, str], bool], access: str = "PUBLIC",
                 max_age: timedelta = timedelta(days=180), path: str | Path = ":memory:",
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 revocations: RevocationLog | None = None):
        self.register = register
        self.purpose = opaque_id(purpose, "research purpose")
        if access not in ("PUBLIC", "PRIVATE") or not isinstance(max_age, timedelta) or max_age <= timedelta(0):
            raise ContractError("invalid corpus access class or freshness interval")
        self.access, self.max_age = access, max_age
        self._authorized, self._clock = authorized, clock
        self._revocations = revocations
        self._ready = False
        self._db = _open_private_index(path)
        self._db.row_factory = sqlite3.Row
        self._db.create_function("research_search_key", 1, search_key, deterministic=True)
        try:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS research_manifest (
                    source_id TEXT PRIMARY KEY, metadata TEXT NOT NULL, state TEXT NOT NULL,
                    reason TEXT, sha256 TEXT, normalized_sha256 TEXT, indexed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS research_revision (
                    source_id TEXT NOT NULL, revision TEXT NOT NULL, sha256 TEXT NOT NULL,
                    observed_at TEXT NOT NULL, PRIMARY KEY (source_id, revision)
                );
                CREATE TABLE IF NOT EXISTS research_withdrawal (source_id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS research_scope (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), purpose TEXT NOT NULL, access TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_chunk (
                    id INTEGER PRIMARY KEY, source_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    evidence_id TEXT NOT NULL UNIQUE, locator TEXT NOT NULL, text TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS research_chunk_source ON research_chunk (source_id);
                CREATE TABLE IF NOT EXISTS research_search_format (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), version INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_revocation_scope (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), external INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_claim (
                    source_id TEXT NOT NULL, domain TEXT NOT NULL, claim_id TEXT NOT NULL,
                    statement_digest TEXT NOT NULL, PRIMARY KEY (source_id, claim_id)
                );
                CREATE INDEX IF NOT EXISTS research_claim_domain ON research_claim (domain, claim_id);
            """)
            with self._db:
                self._db.execute("INSERT OR IGNORE INTO research_scope VALUES (1, ?, ?)", (purpose, access))
                scope = self._db.execute("SELECT purpose, access FROM research_scope").fetchone()
                if tuple(scope) != (purpose, access):
                    raise ContractError("research index is bound to another purpose or access class")
                self._db.execute("INSERT OR IGNORE INTO research_revocation_scope VALUES (1, ?)",
                                 (int(revocations is not None),))
                (required,) = self._db.execute("SELECT external FROM research_revocation_scope").fetchone()
                if required and revocations is None:
                    raise ContractError("research index requires its external withdrawal authority")
                if revocations is not None and not required:
                    self._db.execute("UPDATE research_revocation_scope SET external=1")
            self._open_search()
            for row in self._db.execute("SELECT source_id FROM research_withdrawal"):
                self.register.withdraw(row["source_id"])
        except BaseException:
            self._db.close()
            raise

    def _open_search(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")
        with self._db:
            version = self._db.execute("SELECT version FROM research_search_format").fetchone()
            if version is not None and version[0] == _SEARCH_FORMAT:
                return
            for name in ("research_chunk_insert", "research_chunk_delete"):
                self._db.execute(f"DROP TRIGGER IF EXISTS {name}")
            self._db.execute("DROP TABLE IF EXISTS research_fts")
            self._db.execute("""CREATE VIRTUAL TABLE research_fts USING fts5(
                text, content='research_chunk', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
            )""")
            self._db.execute("""CREATE TRIGGER research_chunk_insert AFTER INSERT ON research_chunk BEGIN
                INSERT INTO research_fts(rowid, text) VALUES (new.id, research_search_key(new.text));
            END""")
            self._db.execute("""CREATE TRIGGER research_chunk_delete AFTER DELETE ON research_chunk BEGIN
                INSERT INTO research_fts(research_fts, rowid, text)
                VALUES ('delete', old.id, research_search_key(old.text));
            END""")
            self._db.execute("INSERT INTO research_fts(rowid, text) SELECT id, research_search_key(text) FROM research_chunk")
            self._db.execute("INSERT OR REPLACE INTO research_search_format VALUES (1, ?)", (_SEARCH_FORMAT,))

    def _withdrawn_sources(self) -> frozenset[str] | None:
        if self._revocations is None:
            return frozenset()
        try:
            return frozenset(key for target, key in self._revocations.denied() if target == "research-source")
        except Exception:
            return None

    def _sync_withdrawals(self) -> None:
        withdrawn = self._withdrawn_sources()
        if withdrawn is None:
            raise ImportInterrupted("research withdrawal authority unavailable")
        with self._db:
            for source_id in withdrawn:
                self.register.withdraw(source_id)
                if self._db.execute("SELECT 1 FROM research_withdrawal WHERE source_id=?",
                                    (source_id,)).fetchone() is None:
                    self._mark_withdrawn(source_id)

    def close(self) -> None:
        self._ready = False
        self._db.close()

    def _time(self) -> datetime:
        now = self._clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise ContractError("timezone-aware research clock required")
        return now

    def _reason(self, record: ResearchRecord, now: datetime) -> str | None:
        if record.state is ResearchState.WITHDRAWN or record.source_id in self.register.revoked:
            return "withdrawn"
        if record.issue is not None:
            return record.issue.value
        if record.rights is RightsState.DENIED or record.facts is FactState.REJECTED:
            return "review_denied"
        if record.facts is FactState.CONTRADICTORY:
            return "contradictory_review"
        if record.tests is TestState.FAILED:
            return "failed_test"
        if record.document_format is None:
            return "unsupported_document_format"
        if record.modified_at is None or record.domain == "unclassified":
            return "incomplete_metadata"
        if record.modified_at > now:
            return "future_source_date"
        if now - record.modified_at > self.max_age:
            return "stale_source"
        if not self.register.can_retrieve(record.source_id, record.revision, self.access):
            return "review_pending"
        try:
            if (self._authorized(record, self.purpose) is True
                    and self.register.records.get(record.source_id) == record
                    and self.register.can_retrieve(record.source_id, record.revision, self.access)):
                return None
        except Exception:
            return "authorization_unavailable"
        return "unauthorized"

    def _manifest(self, source_id: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM research_manifest WHERE source_id=?", (source_id,)).fetchone()

    def source_manifest(self, source_id: str) -> dict | None:
        """Private operator receipt. It includes metadata and checksums, never content."""
        row = self._manifest(source_id)
        if row is None:
            return None
        return {"schema_version": "1", "source": json.loads(row["metadata"]),
                "ingestion_state": row["state"], "reason": row["reason"],
                "sha256": row["sha256"], "normalized_sha256": row["normalized_sha256"],
                "indexed_at": row["indexed_at"]}

    def _store(self, record: ResearchRecord, state: str, reason: str | None, *,
               raw_sha: str | None = None, normalized_sha: str | None = None,
               indexed_at: str | None = None) -> None:
        self._db.execute("""
            INSERT INTO research_manifest VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_id) DO UPDATE SET metadata=excluded.metadata, state=excluded.state,
                reason=excluded.reason, sha256=excluded.sha256,
                normalized_sha256=excluded.normalized_sha256, indexed_at=excluded.indexed_at
        """, (record.source_id, _metadata(record), state, reason, raw_sha, normalized_sha, indexed_at))

    def _purge(self, source_id: str) -> None:
        self._db.execute("DELETE FROM research_chunk WHERE source_id=?", (source_id,))
        self._db.execute("DELETE FROM research_claim WHERE source_id=?", (source_id,))

    def _block(self, record: ResearchRecord, reason: str, raw_sha: str | None = None) -> None:
        self._purge(record.source_id)
        state = "withdrawn" if reason == "withdrawn" else "quarantined"
        self._store(record, state, reason, raw_sha=raw_sha)

    def _mark_withdrawn(self, source_id: str) -> None:
        self._db.execute("INSERT OR IGNORE INTO research_withdrawal VALUES (?)", (source_id,))
        self._purge(source_id)
        record = self.register.records.get(source_id)
        if record is None:
            self._db.execute("""UPDATE research_manifest SET state='withdrawn', reason='withdrawn'
                WHERE source_id=?""", (source_id,))
        else:
            self._store(record, "withdrawn", "withdrawn")

    def withdraw(self, source_id: str, *, owner_receipt: str | None = None) -> RevocationCheckpoint | None:
        checkpoint = None
        if self._revocations is not None:
            if owner_receipt is None:
                raise PermissionError("research withdrawal requires an owner receipt")
            checkpoint = self._revocations.revoke(Revocation("research-source", source_id, owner_receipt))
        self.register.withdraw(source_id)
        with self._db:
            self._mark_withdrawn(source_id)
        return checkpoint

    def _prepare(self, now: datetime, retry_quarantined: bool) -> list[ResearchRecord]:
        pending = []
        with self._db:
            for row in self._db.execute("SELECT source_id FROM research_withdrawal"):
                self.register.withdraw(row["source_id"])
            for key in self.register.revoked:
                self._mark_withdrawn(key)
            prior = {row["source_id"]: row for row in self._db.execute("SELECT * FROM research_manifest")}
            for key in prior.keys() - self.register.records.keys() - self.register.revoked:
                if prior[key]["state"] != "removed":
                    self._purge(key)
                    self._db.execute("""UPDATE research_manifest SET state='removed', reason='missing_source'
                        WHERE source_id=?""", (key,))
            for key, record in sorted(self.register.records.items()):
                if key in self.register.revoked:
                    continue
                old = prior.get(key)
                same = old is not None and old["metadata"] == _metadata(record)
                reason = self._reason(record, now)
                if reason is not None:
                    if not same or old["reason"] != reason:
                        self._block(record, reason)
                elif not same:
                    self._block(record, "awaiting_import")
                    pending.append(record)
                elif old["state"] != "indexed" and (
                    retry_quarantined or old["sha256"] is None or old["reason"] in _RECHECK_REASONS
                ):
                    pending.append(record)
        return pending

    def refresh(self, source: RevisionSource, *, retry_quarantined: bool = False) -> int:
        """Reconcile a full listing and import eligible changed documents. Return committed imports."""
        self._ready = False
        self._sync_withdrawals()
        try:
            self.register.reconcile(source)
        except Exception:
            raise ImportInterrupted("research inventory unavailable") from None
        pending = self._prepare(self._time(), retry_quarantined)
        imported = [record.source_id for record in pending if self._import(source, record)]
        with self._db:
            for source_id in self.register.revoked:
                if self._db.execute("SELECT 1 FROM research_withdrawal WHERE source_id=?",
                                    (source_id,)).fetchone() is None:
                    self._mark_withdrawn(source_id)
        self._sync_withdrawals()
        self._ready = True
        return sum(self._manifest(source_id)["state"] == "indexed" for source_id in imported)

    def _record_current(self, record: ResearchRecord) -> bool:
        withdrawn = self._withdrawn_sources()
        return (withdrawn is not None and record.source_id not in withdrawn
                and self.register.records.get(record.source_id) == record
                and self._reason(record, self._time()) is None and self._withdrawn_sources() == withdrawn)

    def _import(self, source: RevisionSource, record: ResearchRecord) -> bool:
        if not self._record_current(record):
            return False
        try:
            reply = source.read_revision(record.source_id, record.revision, MAX_DOCUMENT_BYTES)
        except PermissionError:
            reason = "source_unavailable"
        except ContractError:
            reason = "invalid_source_receipt"
        except Exception:
            raise ImportInterrupted("research document read interrupted") from None
        else:
            if not self._record_current(record):
                return False
            if not isinstance(reply, RevisionContent) or reply.revision != record.revision:
                reason = "revision_mismatch"
            elif len(reply.content) > MAX_DOCUMENT_BYTES:
                reason = "document_byte_limit"
            else:
                return self._ingest(record, reply.content)
        with self._db:
            if self._record_current(record):
                self._block(record, reason)
        return False

    def _ingest(self, record: ResearchRecord, payload: bytes) -> bool:
        raw_sha = sha256(payload).hexdigest()
        parsed = None
        reason = None
        if record.sha256 is not None and record.sha256 != raw_sha:
            reason = "checksum_mismatch"
        else:
            try:
                parsed = parse_document(payload, record.document_format)
            except DocumentError as exc:
                reason = str(exc)
        now = self._time()
        if not self._record_current(record):
            return False
        with self._db:
            if self._db.execute("SELECT 1 FROM research_withdrawal WHERE source_id=?",
                                (record.source_id,)).fetchone():
                return False
            if reason != "checksum_mismatch":
                key = (record.source_id, record.revision)
                self._db.execute("INSERT OR IGNORE INTO research_revision VALUES (?, ?, ?, ?)",
                                 (*key, raw_sha, now.isoformat()))
                pin = self._db.execute("SELECT sha256 FROM research_revision WHERE source_id=? AND revision=?",
                                       key).fetchone()
                if pin["sha256"] != raw_sha:
                    reason = "revision_checksum_changed"
            if parsed is None or reason is not None:
                self._block(record, reason or "invalid_document", raw_sha)
                return False
            return self._index(record, parsed, now)

    def _index(self, record: ResearchRecord, parsed: ParsedDocument, now: datetime) -> bool:
        source_id = record.source_id
        self._purge(source_id)
        self._db.executemany("INSERT OR IGNORE INTO research_claim VALUES (?, ?, ?, ?)", (
            (source_id, record.domain, unit.claim_id, unit.statement_digest)
            for unit in parsed.units if unit.claim_id is not None
        ))
        conflicts = [row["source_id"] for row in self._db.execute("""
            SELECT DISTINCT other.source_id, manifest.metadata
            FROM research_claim AS own JOIN research_claim AS other
                ON own.domain=other.domain AND own.claim_id=other.claim_id
                   AND own.statement_digest<>other.statement_digest
            JOIN research_manifest AS manifest ON manifest.source_id = other.source_id
            WHERE own.source_id=?
        """, (source_id,)) if (
            (other := self._visible(row["source_id"], row["metadata"], now)) is not None
            and self._record_current(other)
        )]
        if conflicts:
            self._store(record, "quarantined", "contradictory_claims", raw_sha=parsed.sha256,
                        normalized_sha=parsed.normalized_sha256)
            for key in [source_id, *conflicts]:
                self._db.execute("DELETE FROM research_chunk WHERE source_id=?", (key,))
                self._db.execute("""UPDATE research_manifest SET state='quarantined',
                    reason='contradictory_claims', indexed_at=NULL WHERE source_id=?""", (key,))
            return False
        self._store(record, "indexed", None, raw_sha=parsed.sha256,
                    normalized_sha=parsed.normalized_sha256, indexed_at=now.isoformat())
        for ordinal, unit in enumerate(parsed.units):
            key = json.dumps((source_id, record.revision, unit.locator), separators=(",", ":"))
            evidence_id = "research:" + sha256(key.encode()).hexdigest()
            self._db.execute("INSERT INTO research_chunk(source_id, ordinal, evidence_id, locator, text) "
                             "VALUES (?, ?, ?, ?, ?)", (source_id, ordinal, evidence_id, unit.locator, unit.text))
        return True

    def _visible(self, source_id: str, metadata: str, now: datetime) -> ResearchRecord | None:
        record = self.register.records.get(source_id)
        if (record is None or metadata != _metadata(record) or self._reason(record, now) is not None
                or self._db.execute("SELECT 1 FROM research_withdrawal WHERE source_id=?", (source_id,)).fetchone()):
            return None
        return record

    def lookup(self, evidence_id: str) -> tuple[EvidenceRef, str] | None:
        if not self._ready:
            return None
        withdrawn = self._withdrawn_sources()
        if withdrawn is None:
            return None
        row = self._db.execute("""
            SELECT chunk.id, manifest.source_id, manifest.metadata FROM research_chunk AS chunk
            JOIN research_manifest AS manifest USING(source_id)
            WHERE chunk.evidence_id=? AND manifest.state='indexed'
        """, (evidence_id,)).fetchone()
        if row is None or row["source_id"] in withdrawn:
            return None
        record = self._visible(row["source_id"], row["metadata"], self._time())
        if record is None:
            return None
        body = self._db.execute("SELECT locator, text FROM research_chunk WHERE id=? AND evidence_id=?",
                                (row["id"], evidence_id)).fetchone()
        if (body is None or self._visible(row["source_id"], row["metadata"], self._time()) is None
                or self._withdrawn_sources() != withdrawn):
            return None
        ref = EvidenceRef(evidence_id, record.revision, record.source_id + body["locator"],
                          Visibility(record.access), reviewed=True)
        return ref, body["text"]

    def search(self, text: str, limit: int = 5) -> list[tuple[EvidenceRef, str]]:
        if (not self._ready or not isinstance(text, str) or not text.strip() or len(text) > 2000
                or "\0" in text or type(limit) is not int or not 1 <= limit <= 20):
            return []
        try:
            text.encode("utf-8")
        except UnicodeError:
            return []
        query = search_key(text)
        if not query or len(query) > 4000:
            return []
        withdrawn = self._withdrawn_sources()
        if withdrawn is None:
            return []
        now = self._time()
        visible = {row["source_id"] for row in self._db.execute(
            "SELECT source_id, metadata FROM research_manifest WHERE state='indexed'"
        ) if row["source_id"] not in withdrawn and self._visible(row["source_id"], row["metadata"], now) is not None}
        if not visible:
            return []
        self._db.create_function("research_visible", 1, visible.__contains__, deterministic=True)
        phrase = literal_fts_phrase(query)
        rows = self._db.execute("""
            SELECT chunk.evidence_id, chunk.ordinal, manifest.normalized_sha256
            FROM research_fts JOIN research_chunk AS chunk ON research_fts.rowid=chunk.id
            JOIN research_manifest AS manifest USING(source_id)
            WHERE research_fts MATCH ? AND research_visible(chunk.source_id)
            ORDER BY chunk.source_id, chunk.ordinal
        """, (phrase,))
        result, seen = [], set()
        for row in rows:
            key = (row["normalized_sha256"], row["ordinal"])
            if key not in seen and (entry := self.lookup(row["evidence_id"])) is not None:
                seen.add(key)
                result.append(entry)
                if len(result) == limit:
                    break
        verified = [entry for entry in result if self.lookup(entry[0].evidence_id) == entry]
        return verified if self._withdrawn_sources() == withdrawn else []

    def industry_coverage(self) -> dict:
        """Share eligible counts and known gaps across reviewed industry topics."""
        report = self.coverage(INDUSTRY_DOMAINS)
        if not report["inventory_current"]:
            report["missing_domains"] = []
        return {**report, "domains": {domain: {key: counts[key] for key in ("eligible", "duplicates")}
                                      for domain, counts in report["domains"].items()}}

    def coverage(self, expected_domains: Iterable[str]) -> dict:
        """Aggregate eligible coverage and gaps for caller-selected topics, without IDs or text."""
        domains = {opaque_id(domain, "research domain"): {"eligible": 0, "duplicates": 0, "stale": 0,
                                                         "quarantined": 0}
                   for domain in expected_domains}
        content = {domain: set() for domain in domains}
        withdrawn = self._withdrawn_sources()
        ready = self._ready and withdrawn is not None
        if ready:
            now = self._time()
            for record in tuple(self.register.records.values()):
                if record.domain not in domains or record.source_id in withdrawn or (
                        self.access == "PUBLIC" and record.access != "PUBLIC"):

                    continue
                counts = domains[record.domain]
                row = self._manifest(record.source_id)
                reason = self._reason(record, now)
                if reason == "stale_source":
                    counts["stale"] += 1
                elif (row is None or row["state"] != "indexed" or reason is not None
                      or self._visible(record.source_id, row["metadata"], now) is None):
                    counts["quarantined"] += 1
                elif row["normalized_sha256"] in content[record.domain]:
                    counts["duplicates"] += 1
                else:
                    content[record.domain].add(row["normalized_sha256"])
                    counts["eligible"] += 1
        if ready and self._withdrawn_sources() != withdrawn:
            ready = False
            domains = {key: dict.fromkeys(counts, 0) for key, counts in domains.items()}
        return {"schema_version": "1", "inventory_current": ready, "domains": domains,
                "missing_domains": sorted(domain for domain, counts in domains.items() if not counts["eligible"])}
