"""Owner-controlled withdrawal records with an independent, live checkpoint."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
from os import PathLike
import re
import sqlite3

from ..contracts import opaque_id

_TARGETS = frozenset({"record", "evidence", "reviewer", "receipt", "research-source"})


@dataclass(frozen=True, slots=True)
class RevocationCheckpoint:
    count: int
    digest: str

    def __post_init__(self) -> None:
        if (type(self.count) is not int or self.count < 0 or not isinstance(self.digest, str)
                or re.fullmatch(r"[0-9a-f]{64}", self.digest) is None):
            raise ValueError("invalid revocation checkpoint")


@dataclass(frozen=True, slots=True)
class Revocation:
    target: str
    identifier: str
    owner_receipt: str

    def __post_init__(self) -> None:
        if self.target not in _TARGETS:
            raise ValueError("invalid revocation target")
        opaque_id(self.identifier, "revoked identifier")
        opaque_id(self.owner_receipt, "owner receipt")


def _checkpoint(rows: tuple[Revocation, ...]) -> RevocationCheckpoint:
    payload = json.dumps([(row.target, row.identifier, row.owner_receipt) for row in rows],
                         separators=(",", ":")).encode("utf-8")
    return RevocationCheckpoint(len(rows), hashlib.sha256(payload).hexdigest())


EMPTY_CHECKPOINT = _checkpoint(())


class RevocationLog:
    """Keep the journal and caller-owned checkpoint outside recall backups."""

    def __init__(self, path: str | PathLike, *, current_checkpoint: Callable[[], RevocationCheckpoint],
                 owner_authorized: Callable[[Revocation], bool]) -> None:
        self.current_checkpoint = current_checkpoint
        self.owner_authorized = owner_authorized
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS revocation (
            sequence INTEGER PRIMARY KEY, target TEXT NOT NULL, identifier TEXT NOT NULL,
            owner_receipt TEXT NOT NULL UNIQUE, UNIQUE (target, identifier))""")

    def close(self) -> None:
        self.db.close()

    def _rows(self) -> tuple[Revocation, ...]:
        return tuple(Revocation(*row) for row in self.db.execute(
            "SELECT target, identifier, owner_receipt FROM revocation ORDER BY sequence"))

    def _confirmed(self) -> tuple[Revocation, ...]:
        rows = self._rows()
        head = self.current_checkpoint()
        if not isinstance(head, RevocationCheckpoint) or head != _checkpoint(rows):
            raise PermissionError("withdrawal authority differs from the current checkpoint")
        return rows

    def denied(self) -> frozenset[tuple[str, str]]:
        return frozenset((row.target, row.identifier) for row in self._confirmed())

    def revoke(self, event: Revocation) -> RevocationCheckpoint:
        """Commit an owner-approved withdrawal and return its checkpoint for publication."""
        if not isinstance(event, Revocation) or self.owner_authorized(event) is not True:
            raise PermissionError("withdrawal lacks owner authorization")
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            rows = self._confirmed()
            for row in rows:
                if (row.target, row.identifier) == (event.target, event.identifier) or row.owner_receipt == event.owner_receipt:
                    if row == event:
                        return _checkpoint(rows)
                    raise ValueError("withdrawal identifier or owner receipt collision")
            self.db.execute("INSERT INTO revocation(target, identifier, owner_receipt) VALUES (?, ?, ?)",
                            (event.target, event.identifier, event.owner_receipt))
            return _checkpoint((*rows, event))
