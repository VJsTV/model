"""Metadata-only research inventory with explicit admission; never calls Google Drive."""
from __future__ import annotations
from dataclasses import dataclass, replace
from enum import Enum
from typing import Protocol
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

    def __post_init__(self):
        opaque_id(self.source_id, "source_id")
        opaque_id(self.revision, "revision")
        opaque_id(self.parent_id, "parent_id")
        if not self.title or len(self.title) > 250:
            raise ContractError("invalid research title")
        if self.owner_scope != "VJsTV":
            raise ContractError("only VJsTV research is accepted")
        if self.access not in ("PUBLIC", "RESTRICTED", "PRIVATE"):
            raise ContractError("invalid access class")

class PageSource(Protocol):
    def page(self, cursor: str | None) -> tuple[list[ResearchRecord], str | None]: ...

class FakeDrive:
    def __init__(self, pages: list[list[ResearchRecord]]):
        self.pages = pages

    def page(self, cursor: str | None) -> tuple[list[ResearchRecord], str | None]:
        n = 0 if cursor is None else int(cursor)
        if n < 0 or n >= len(self.pages):
            return [], None
        next_cursor = str(n+1) if n+1 < len(self.pages) else None
        return list(self.pages[n]), next_cursor

class AdmissionRegister:
    def __init__(self):
        self.records: dict[str, ResearchRecord] = {}
        self.revoked: set[str] = set()

    def collect(self, source: PageSource, max_pages: int = 1000) -> int:
        cursor = None
        seen = set()
        count = 0
        for _ in range(max_pages):
            if cursor in seen:
                raise ContractError("pagination cycle")
            seen.add(cursor)
            batch, new_cursor = source.page(cursor)
            for record in batch:
                self.records[record.source_id] = record
                count += 1
            if new_cursor is None:
                return count
            cursor = new_cursor
        raise ContractError("pagination exceeds bound")

    def admit(self, source_id: str, expected_revision: str, reviewer_verified: bool) -> bool:
        rec = self.records.get(source_id)
        if rec is None or rec.revision != expected_revision or source_id in self.revoked:
            return False
        if not reviewer_verified or rec.rights is not RightsState.VERIFIED or rec.state is ResearchState.WITHDRAWN:
            return False
        self.records[source_id] = replace(rec, state=ResearchState.ADMITTED)
        return True

    def withdraw(self, source_id: str):
        self.revoked.add(source_id)
        if source_id in self.records:
            self.records[source_id] = replace(self.records[source_id], state=ResearchState.WITHDRAWN)

    def can_retrieve(self, source_id: str, revision: str, access: str = "PUBLIC") -> bool:
        rec = self.records.get(source_id)
        return bool(rec and rec.revision == revision and source_id not in self.revoked
                    and rec.state is ResearchState.ADMITTED and rec.rights is RightsState.VERIFIED
                    and (rec.access == "PUBLIC" or access == "PRIVATE"))
