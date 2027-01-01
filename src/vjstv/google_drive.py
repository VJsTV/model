"""Read-only boundary for an owner-supplied Google Drive transport."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
from typing import Protocol

from .contracts import ContractError, opaque_id
from .drive import InventoryIssue, ResearchRecord, ResearchState, RevisionContent, RightsState, _pending


class DriveEntryKind(str, Enum):
    DOCUMENT = "document"
    FOLDER = "folder"
    SHORTCUT = "shortcut"
    INACCESSIBLE = "inaccessible"


@dataclass(frozen=True, slots=True)
class DriveEntry:
    record: ResearchRecord
    kind: DriveEntryKind = DriveEntryKind.DOCUMENT

    def __post_init__(self) -> None:
        if not isinstance(self.record, ResearchRecord) or not isinstance(self.kind, DriveEntryKind):
            raise ContractError("invalid Drive entry")


class GoogleDriveReader(Protocol):
    """Implemented by a private, pre-authorized client with read-only scope."""

    def list_children(self, parent_id: str, cursor: str | None) -> tuple[list[DriveEntry], str | None]:
        """List immediate children, following provider pagination even on empty pages."""
        ...

    def read_revision(self, root_id: str, source_id: str, revision: str,
                      max_bytes: int) -> RevisionContent:
        """Enforce current root membership and obtain the exact revision within the byte limit."""
        ...


class GoogleDriveSource:
    """Flatten an owner-selected subtree into one complete logical inventory page."""

    def __init__(self, reader: GoogleDriveReader, root_id: str, *, max_pages: int = 1000):
        self._reader = reader
        self._root = opaque_id(root_id, "root_id")
        if type(max_pages) is not int or not 1 <= max_pages <= 1000:
            raise ContractError("invalid Drive page bound")
        self._max_pages = max_pages
        self._available: dict[str, str] = {}

    def page(self, cursor: str | None) -> tuple[list[ResearchRecord], str | None]:
        if cursor is not None:
            raise ContractError("invalid Google Drive snapshot cursor")
        scan = {}
        self._available = scan
        folders = deque([self._root])
        discovered: dict[str, str | None] = {self._root: None}
        records: list[ResearchRecord] = []
        pages = entries = 0
        while folders:
            parent = folders.popleft()
            token = None
            seen = set()
            while True:
                if token in seen or pages >= self._max_pages:
                    raise ContractError("Drive pagination cycle or page bound exceeded")
                seen.add(token)
                batch, token = self._reader.list_children(parent, token)
                pages += 1
                if not isinstance(batch, list):
                    raise ContractError("invalid Drive page")
                entries += len(batch)
                if entries > 10_000:
                    raise ContractError("Drive inventory exceeds record bound")
                for entry in batch:
                    if not isinstance(entry, DriveEntry):
                        raise ContractError("invalid Drive entry")
                    record = _pending(entry.record)
                    if (entry.record.rights is RightsState.DENIED
                            or entry.record.state is ResearchState.WITHDRAWN):
                        record = replace(record, rights=RightsState.DENIED)
                    if record.parent_id != parent or record.source_id == self._root:
                        records.append(replace(record, issue=InventoryIssue.OUTSIDE_ROOT))
                    elif record.issue is not None or record.rights is RightsState.DENIED:
                        records.append(record)
                    elif entry.kind is DriveEntryKind.FOLDER:
                        if record.source_id not in discovered:
                            discovered[record.source_id] = parent
                            folders.append(record.source_id)
                        elif discovered[record.source_id] != parent:
                            raise ContractError("conflicting Drive folder parents")
                    elif entry.kind is DriveEntryKind.SHORTCUT:
                        records.append(replace(record, issue=InventoryIssue.SHORTCUT))
                    elif entry.kind is DriveEntryKind.INACCESSIBLE:
                        records.append(replace(record, issue=InventoryIssue.INACCESSIBLE))
                    else:
                        records.append(record)
                if token is None:
                    break
                if not isinstance(token, str):
                    raise ContractError("invalid Drive page token")

        candidates: dict[str, ResearchRecord] = {}
        conflicts = set()
        for record in records:
            previous = candidates.setdefault(record.source_id, record)
            if previous != record:
                conflicts.add(record.source_id)
        if self._available is not scan:
            raise ContractError("Drive inventory changed during scan")
        self._available = {key: record.revision for key, record in candidates.items()
                           if record.issue is None and record.rights is not RightsState.DENIED
                           and key not in conflicts}
        return records, None

    def read_revision(self, source_id: str, revision: str, max_bytes: int) -> RevisionContent:
        inventory = self._available
        if inventory.get(source_id) != revision:
            raise PermissionError("source revision is outside the current inventory")
        if type(max_bytes) is not int or max_bytes < 1:
            raise ContractError("invalid source byte limit")
        result = self._reader.read_revision(self._root, source_id, revision, max_bytes)
        if inventory is not self._available:
            raise ContractError("Drive inventory changed during read")
        if not isinstance(result, RevisionContent) or result.revision != revision:
            raise ContractError("source revision changed during read")
        if len(result.content) > max_bytes:
            raise ContractError("source byte limit exceeded")
        return result
