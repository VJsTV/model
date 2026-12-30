"""Metadata inventory, explicit admission, and a read-only revision interface."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Protocol
from unicodedata import normalize

from .contracts import ContractError, opaque_id


class ResearchState(str, Enum):
    REVIEW_PENDING = "REVIEW_PENDING"
    ADMITTED = "ADMITTED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"


class RightsState(str, Enum):
    NOT_VERIFIED = "NOT_VERIFIED"
    VERIFIED = "VERIFIED"
    DENIED = "DENIED"


class TestState(str, Enum):
    NOT_EXECUTED = "NOT_EXECUTED"
    PASSED = "PASSED"
    FAILED = "FAILED"


class FactState(str, Enum):
    REVIEW_PENDING = "REVIEW_PENDING"
    VERIFIED = "VERIFIED"
    CONTRADICTORY = "CONTRADICTORY"
    REJECTED = "REJECTED"


class DocumentFormat(str, Enum):
    MARKDOWN = "markdown"
    TEXT = "text"
    JSON = "json"
    CSV = "csv"
    TSV = "tsv"


class InventoryIssue(str, Enum):
    OUTSIDE_ROOT = "outside_root"
    SHORTCUT = "shortcut"
    INACCESSIBLE = "inaccessible"
    CONFLICTING_METADATA = "conflicting_metadata"


@dataclass(frozen=True, slots=True)
class ResearchRecord:
    source_id: str
    revision: str
    title: str
    parent_id: str
    owner_scope: str
    rights: RightsState = RightsState.NOT_VERIFIED
    tests: TestState = TestState.NOT_EXECUTED
    state: ResearchState = ResearchState.REVIEW_PENDING
    access: str = "RESTRICTED"
    facts: FactState = FactState.REVIEW_PENDING
    document_format: DocumentFormat | None = None
    modified_at: datetime | None = None
    author_id: str | None = None
    domain: str = "unclassified"
    sha256: str | None = None
    issue: InventoryIssue | None = None

    def __post_init__(self) -> None:
        opaque_id(self.source_id, "source_id")
        opaque_id(self.revision, "revision")
        opaque_id(self.parent_id, "parent_id")
        if not isinstance(self.title, str) or len(self.title) > 250:
            raise ContractError("invalid research title")
        title = " ".join(normalize("NFC", self.title).split())
        if not title or any(ord(char) < 32 for char in title):
            raise ContractError("invalid research title")
        object.__setattr__(self, "title", title)
        if self.owner_scope != "VJsTV":
            raise ContractError("only VJsTV research is accepted")
        if self.access not in ("PUBLIC", "RESTRICTED", "PRIVATE"):
            raise ContractError("invalid access class")
        if not (isinstance(self.rights, RightsState) and isinstance(self.tests, TestState)
                and isinstance(self.state, ResearchState) and isinstance(self.facts, FactState)):
            raise ContractError("invalid research review state")
        if self.document_format is not None and not isinstance(self.document_format, DocumentFormat):
            raise ContractError("invalid document format")
        if self.modified_at is not None and (
            not isinstance(self.modified_at, datetime) or self.modified_at.utcoffset() is None
        ):
            raise ContractError("timezone-aware modification time required")
        if self.author_id is not None:
            opaque_id(self.author_id, "author_id")
        opaque_id(self.domain, "domain")
        if self.sha256 is not None and (
            not isinstance(self.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.sha256)
        ):
            raise ContractError("invalid source checksum")
        if self.issue is not None and not isinstance(self.issue, InventoryIssue):
            raise ContractError("invalid inventory issue")

    def to_manifest(self) -> dict:
        """Serialize metadata for private storage or an authorized local handoff."""
        fields = asdict(self)
        fields["modified_at"] = (
            self.modified_at.astimezone(timezone.utc).isoformat() if self.modified_at is not None else None
        )
        return {"schema_version": "1", **fields}


class PageSource(Protocol):
    def page(self, cursor: str | None) -> tuple[list[ResearchRecord], str | None]: ...


@dataclass(frozen=True, slots=True)
class RevisionContent:
    revision: str
    content: bytes

    def __post_init__(self) -> None:
        opaque_id(self.revision, "revision")
        if not isinstance(self.content, bytes):
            raise ContractError("source did not return bytes")


class RevisionSource(PageSource, Protocol):
    def read_revision(self, source_id: str, revision: str, max_bytes: int) -> RevisionContent:
        """Return a bounded exact revision, or raise if inaccessible or changed."""
        ...


class FakeDrive:
    def __init__(self, pages: list[list[ResearchRecord]], *,
                 documents: dict[tuple[str, str], bytes] | None = None):
        self.pages = pages
        self.documents = {} if documents is None else documents

    def page(self, cursor: str | None) -> tuple[list[ResearchRecord], str | None]:
        n = 0 if cursor is None else int(cursor)
        if n < 0 or n >= len(self.pages):
            return [], None
        next_cursor = str(n + 1) if n + 1 < len(self.pages) else None
        return list(self.pages[n]), next_cursor

    def read_revision(self, source_id: str, revision: str, max_bytes: int) -> RevisionContent:
        payload = self.documents.get((source_id, revision))
        if payload is None:
            raise PermissionError("source revision unavailable")
        if len(payload) > max_bytes:
            raise ContractError("source byte limit exceeded")
        return RevisionContent(revision, payload)


def _pending(record: ResearchRecord) -> ResearchRecord:
    return replace(record, state=ResearchState.REVIEW_PENDING, facts=FactState.REVIEW_PENDING,
                   rights=RightsState.NOT_VERIFIED, tests=TestState.NOT_EXECUTED)


class AdmissionRegister:
    def __init__(self) -> None:
        self.records: dict[str, ResearchRecord] = {}
        self.revoked: set[str] = set()

    def _walk(self, source: PageSource, max_pages: int) -> list[ResearchRecord]:
        cursor = None
        seen = set()
        records = []
        for _ in range(max_pages):
            if cursor in seen:
                raise ContractError("pagination cycle")
            seen.add(cursor)
            batch, cursor = source.page(cursor)
            if len(records) + len(batch) > 10_000:
                raise ContractError("inventory exceeds record bound")
            if not all(isinstance(record, ResearchRecord) for record in batch):
                raise ContractError("invalid inventory record")
            records.extend(batch)
            if cursor is None:
                return records
            if not isinstance(cursor, str):
                raise ContractError("invalid page cursor")
        raise ContractError("pagination exceeds bound")

    def collect(self, source: PageSource, max_pages: int = 1000) -> int:
        """Merge paginated metadata for existing callers using incremental lists."""
        batch = self._walk(source, max_pages)
        records = self.records.copy()
        for incoming in batch:
            key = incoming.source_id
            if key in self.revoked:
                records[key] = replace(incoming, state=ResearchState.WITHDRAWN)
            elif incoming.state is ResearchState.ADMITTED:
                records[key] = replace(incoming, state=ResearchState.REVIEW_PENDING)
            else:
                records[key] = incoming
        self.records = records
        return len(batch)

    def reconcile(self, source: PageSource, max_pages: int = 1000) -> int:
        """Replace a complete inventory atomically and carry forward only matching local review."""
        records: dict[str, ResearchRecord] = {}
        for record in self._walk(source, max_pages):
            key = record.source_id
            incoming = _pending(record)
            if record.rights is RightsState.DENIED or record.state is ResearchState.WITHDRAWN:
                incoming = replace(incoming, rights=RightsState.DENIED)
            prior = records.get(key)
            if prior is not None and prior != incoming:
                incoming = replace(prior, issue=InventoryIssue.CONFLICTING_METADATA)
            records[key] = incoming

        for key, incoming in records.items():
            previous = self.records.get(key)
            if key in self.revoked:
                records[key] = replace(incoming, state=ResearchState.WITHDRAWN)
            elif (previous is not None and incoming == _pending(previous)
                  and incoming.issue is None and previous.state is not ResearchState.WITHDRAWN):
                records[key] = previous
        self.records = records
        return len(records)

    def review(self, source_id: str, expected_revision: str, *, reviewer_verified: bool,
               rights: RightsState, facts: FactState, tests: TestState) -> bool:
        record = self.records.get(source_id)
        if (record is None or record.revision != expected_revision or source_id in self.revoked
                or record.issue is not None or record.state is ResearchState.WITHDRAWN
                or reviewer_verified is not True):
            return False
        state = ResearchState.REJECTED if facts is FactState.REJECTED else ResearchState.REVIEW_PENDING
        self.records[source_id] = replace(record, rights=rights, facts=facts, tests=tests, state=state)
        return True

    def admit(self, source_id: str, expected_revision: str, reviewer_verified: bool) -> bool:
        record = self.records.get(source_id)
        if (record is None or record.revision != expected_revision or source_id in self.revoked
                or record.issue is not None or reviewer_verified is not True
                or record.rights is not RightsState.VERIFIED
                or record.state in (ResearchState.WITHDRAWN, ResearchState.REJECTED)
                or record.facts in (FactState.CONTRADICTORY, FactState.REJECTED)):
            return False
        self.records[source_id] = replace(record, facts=FactState.VERIFIED, state=ResearchState.ADMITTED)
        return True

    def withdraw(self, source_id: str) -> None:
        opaque_id(source_id, "source_id")
        self.revoked.add(source_id)
        if source_id in self.records:
            self.records[source_id] = replace(self.records[source_id], state=ResearchState.WITHDRAWN)

    def can_retrieve(self, source_id: str, revision: str, access: str = "PUBLIC") -> bool:
        record = self.records.get(source_id)
        return bool(record and record.revision == revision and source_id not in self.revoked
                    and record.state is ResearchState.ADMITTED and record.rights is RightsState.VERIFIED
                    and record.facts is FactState.VERIFIED and record.issue is None
                    and access in ("PUBLIC", "PRIVATE")
                    and (record.access == "PUBLIC" or access == "PRIVATE"))
