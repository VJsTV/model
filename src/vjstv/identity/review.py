"""Append-only, optimistic identity merge and split review journal."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import sqlite3

from ..contracts import ContractError, EvidenceRef, opaque_id, require_version
from .contracts import IdentitySnapshot, array, fingerprint, iso_date, parse_fields, wire


@dataclass(frozen=True, slots=True)
class ReviewChange:
    change_id: str
    snapshot_digest: str
    generation: int
    action: str
    source_id: str
    target_id: str
    reviewer_id: str
    approval_id: str
    reviewed_on: date
    basis: str
    evidence: tuple[EvidenceRef,...]
    reverses: str | None = None

    def __post_init__(self):
        for key in ("change_id","source_id","target_id","reviewer_id","approval_id"):
            opaque_id(getattr(self,key),key)
        if (not isinstance(self.snapshot_digest,str) or len(self.snapshot_digest) != 64
                or any(char not in "0123456789abcdef" for char in self.snapshot_digest)
                or type(self.generation) is not int or not 1 <= self.generation <= 2**53-1
                or type(self.reviewed_on) is not date or self.source_id == self.target_id):
            raise ContractError("invalid identity review target or generation")
        if (not isinstance(self.evidence,tuple) or not 1 <= len(self.evidence) <= 16
                or any(not isinstance(ref,EvidenceRef) or not ref.reviewed for ref in self.evidence)
                or len(set(self.evidence)) != len(self.evidence)):
            raise ContractError("identity review requires recorded evidence")
        if self.action == "merge":
            if self.reverses is not None or self.basis not in ("owner_confirmation","shared_source_record","verified_profile_corroboration"):
                raise ContractError("merge requires an approved non-name basis")
        elif self.action == "split":
            opaque_id(self.reverses,"reversed merge ID")
            if self.basis != "identity_correction":
                raise ContractError("split requires a reviewed correction")
        else:
            raise ContractError("invalid identity review action")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw,Mapping):
            raise ContractError("invalid identity review packet")
        require_version(raw.get("schema_version"))
        return parse_fields(cls,{key:value for key,value in raw.items() if key != "schema_version"},
                            reviewed_on=iso_date,evidence=lambda rows:array(rows,EvidenceRef.parse,16))

    def to_wire(self):
        return {"schema_version":"1", **wire(self)}

    @property
    def digest(self):
        return fingerprint(self.to_wire())


class ReviewJournal:
    """Keep the approved original IDs and their edges immutable across review corrections."""

    def __init__(self, path: str | Path, snapshot: IdentitySnapshot, *,
                 review_verified: Callable[[ReviewChange],bool], evidence_allowed: Callable[[EvidenceRef],bool]):
        self.snapshot_digest = snapshot.digest
        self._entities = {item.entity_id:item for item in snapshot.entities}
        self._review_verified = review_verified
        self._evidence_allowed = evidence_allowed
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS identity_reviews (
            snapshot TEXT NOT NULL, generation INTEGER NOT NULL, change_id TEXT NOT NULL, approval_id TEXT NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(snapshot,generation), UNIQUE(snapshot,change_id), UNIQUE(snapshot,approval_id))""")

    def close(self):
        self.db.close()

    def accepted(self, change):
        try:
            return self._review_verified(change) is True and all(self._evidence_allowed(ref) is True for ref in change.evidence)
        except Exception:
            return False

    def history(self):
        return tuple(ReviewChange.parse(json.loads(row[0])) for row in self.db.execute(
            "SELECT payload FROM identity_reviews WHERE snapshot=? ORDER BY generation",(self.snapshot_digest,)))

    def state(self):
        history = self.history()
        redirects = {}
        for change in history:
            if change.action == "merge":
                redirects[change.source_id] = change
            else:
                del redirects[change.source_id]
        return len(history),redirects

    def generation(self):
        return self.db.execute("SELECT COALESCE(MAX(generation),0) FROM identity_reviews WHERE snapshot=?",
                               (self.snapshot_digest,)).fetchone()[0]

    def append(self, change: ReviewChange) -> bool:
        if (not isinstance(change,ReviewChange) or change.snapshot_digest != self.snapshot_digest
                or not self.accepted(change)):
            raise PermissionError("identity review lacks current approval")
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            existing = self.db.execute("SELECT payload FROM identity_reviews WHERE snapshot=? AND change_id=?",
                                       (self.snapshot_digest,change.change_id)).fetchone()
            payload = json.dumps(change.to_wire(),sort_keys=True,separators=(",",":"))
            if existing:
                if existing[0] != payload:
                    raise ContractError("identity review ID collision")
                return False
            generation,redirects = self.state()
            if change.generation != generation + 1:
                raise ContractError("stale identity review generation")
            if self.db.execute("SELECT 1 FROM identity_reviews WHERE snapshot=? AND approval_id=?",
                               (self.snapshot_digest,change.approval_id)).fetchone():
                raise ContractError("identity approval already used")
            source = self._entities.get(change.source_id)
            target = self._entities.get(change.target_id)
            if source is None or target is None or source.kind != target.kind:
                raise ContractError("missing or incompatible reviewed identities")
            if change.action == "merge":
                if source.withdrawn or target.withdrawn or source.entity_id in redirects or target.entity_id in redirects:
                    raise ContractError("merge requires two active canonical endpoints")
            else:
                prior = redirects.get(source.entity_id)
                if prior is None or prior.change_id != change.reverses or prior.target_id != target.entity_id:
                    raise ContractError("split must reverse the currently active reviewed merge")
                if change.reviewed_on < prior.reviewed_on:
                    raise ContractError("split predates original merge")
            if not self.accepted(change):
                raise PermissionError("identity review approval changed")
            self.db.execute("INSERT INTO identity_reviews VALUES (?,?,?,?,?)",
                            (self.snapshot_digest,change.generation,change.change_id,change.approval_id,payload))
            return True
