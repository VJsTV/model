"""Private SQLite vector storage and live-admitted cosine search."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
from struct import pack, unpack

from ..contracts import ContractError, EvidenceRef
from ..media_assets import canonical_digest
from ..media_catalog import _wire
from ..release_policy import require_digest
from ..rights import RightsAction
from ..timed_media import Access, Source, public_source
from . import Artifact, Modality, Space, Vector, parse_source

_MAX_VECTORS = 50_000
_MAX_COMPONENTS = 2_000_000


def _private_db(path):
    if path == ":memory:":
        return sqlite3.connect(path)
    path = Path(path).absolute()
    directory = path.parent.lstat()
    if (
        not stat.S_ISDIR(directory.st_mode)
        or directory.st_uid != os.getuid()
        or directory.st_mode & 0o077
    ):
        raise PermissionError("embedding storage requires a private owner-only directory")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("embedding database requires an owner-only file")
    finally:
        os.close(fd)
    return sqlite3.connect(path)


class Dependency(StrEnum):
    ASSET = "asset"
    EVIDENCE = "evidence"
    GRANT = "grant"
    SPACE = "space"
    MODEL = "model"


def evidence_key(evidence: EvidenceRef):
    return canonical_digest((evidence.evidence_id, evidence.source_revision))


def grant_key(source: Source):
    return canonical_digest(source.rights.to_wire())


def dependencies(artifact: Artifact):
    source, space = artifact.source, artifact.vector.space
    return {
        (Dependency.ASSET, source.asset_sha256),
        (Dependency.EVIDENCE, evidence_key(source.extraction)),
        (Dependency.GRANT, grant_key(source)),
        (Dependency.MODEL, space.pin.manifest_sha256),
        (Dependency.EVIDENCE, evidence_key(space.pin.license_review)),
        (Dependency.SPACE, space.fingerprint),
    }


class Revocations:
    """Operator-owned tombstones held outside the replaceable search database."""

    def __init__(self, path):
        self.path = Path(path).resolve() if path != ":memory:" else None
        self._db = _private_db(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS tombstones (kind TEXT, digest TEXT, PRIMARY KEY(kind,digest))"
        )

    def close(self):
        self._db.close()

    def add(self, kind, digest):
        if not isinstance(kind, Dependency):
            raise ContractError("unsupported vector dependency")
        require_digest(digest)
        with self._db:
            return bool(
                self._db.execute(
                    "INSERT OR IGNORE INTO tombstones VALUES (?,?)", (kind, digest)
                ).rowcount
            )

    def snapshot(self):
        return frozenset(
            (Dependency(row[0]), row[1])
            for row in self._db.execute("SELECT kind,digest FROM tombstones")
        )


@dataclass(frozen=True, slots=True)
class Snapshot:
    generation: int
    tombstones: frozenset
    records: tuple[Artifact, ...]


@dataclass(frozen=True, slots=True)
class Neighbor:
    artifact: Artifact
    cosine: float


def _signature(vector):
    return sum(1 << index for index, value in enumerate(vector.values[:16]) if value >= 0)


def neighbors(
    query: Vector,
    eligible: tuple[Artifact, ...],
    *,
    limit=10,
    candidate_budget=None,
    group_sources=False,
):
    """Compare one pinned space. Cheap sign buckets are an optional measured control."""
    if not isinstance(query, Vector) or type(limit) is not int or not 1 <= limit <= 100:
        raise ContractError("invalid vector query")
    if candidate_budget is not None and (
        type(candidate_budget) is not int or not limit <= candidate_budget <= _MAX_VECTORS
    ):
        raise ContractError("invalid approximate candidate budget")
    comparable = [row for row in eligible if row.vector.space == query.space]
    if candidate_budget is not None and len(comparable) > candidate_budget:
        signature = _signature(query)
        comparable = sorted(
            comparable, key=lambda row: ((_signature(row.vector) ^ signature).bit_count(), row.id)
        )[:candidate_budget]
    scores = sorted(
        (Neighbor(row, query.cosine(row.vector)) for row in comparable),
        key=lambda row: (-row.cosine, row.artifact.id),
    )
    if not group_sources:
        return tuple(scores[:limit])
    grouped = {}
    for row in scores:
        grouped.setdefault(row.artifact.source, row)
        if len(grouped) == limit:
            break
    return tuple(grouped.values())


class VectorIndex:
    def __init__(self, path, revocations: Revocations):
        if not isinstance(revocations, Revocations):
            raise ContractError("independent revocation ledger required")
        if path != ":memory:" and Path(path).resolve() == revocations.path:
            raise ContractError("vector index and revocation ledger must be separate")
        self.revocations = revocations
        self._db = _private_db(path)
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS current_vectors (id INTEGER PRIMARY KEY CHECK(id=1), generation INTEGER NOT NULL);
            INSERT OR IGNORE INTO current_vectors VALUES (1,0);
            CREATE TABLE IF NOT EXISTS vector_spaces (fingerprint TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS vector_records (
                id TEXT PRIMARY KEY, space TEXT NOT NULL, payload TEXT NOT NULL, values_blob BLOB NOT NULL,
                FOREIGN KEY(space) REFERENCES vector_spaces(fingerprint)
            );
        """)
        self._db.execute("PRAGMA foreign_keys=ON")

    def close(self):
        self._db.close()

    @property
    def generation(self):
        return self._db.execute("SELECT generation FROM current_vectors WHERE id=1").fetchone()[0]

    def _rows(self):
        spaces = {}
        for fingerprint, raw in self._db.execute("SELECT fingerprint,payload FROM vector_spaces"):
            space = Space.parse(json.loads(raw))
            if space.fingerprint != fingerprint:
                raise ContractError("vector space integrity mismatch")
            spaces[fingerprint] = space
        for key, fingerprint, raw, values in self._db.execute(
            "SELECT id,space,payload,values_blob FROM vector_records ORDER BY id"
        ):
            body = json.loads(raw)
            space = spaces[fingerprint]
            if (
                len(values) != space.dimensions * 8
                or sha256(values).hexdigest() != body["vector_sha256"]
                or body["schema_version"] != "1"
            ):
                raise ContractError("vector space or storage integrity mismatch")
            vector = Vector(
                space, Modality(body["vector"]["modality"]), unpack(f"<{space.dimensions}d", values)
            )
            record = Artifact(parse_source(body["source"]), body["input_sha256"], vector)
            if record.id != key:
                raise ContractError("vector lineage integrity mismatch")
            yield record

    @staticmethod
    def _space_wire(space):
        return json.dumps(_wire(asdict(space)), sort_keys=True)

    def replace(self, artifacts: tuple[Artifact, ...], access: Access, *, expected_generation: int):
        """Install a complete new generation, including space changes and empty generations."""
        if (
            not isinstance(artifacts, tuple)
            or len(artifacts) > _MAX_VECTORS
            or any(not isinstance(item, Artifact) for item in artifacts)
            or type(expected_generation) is not int
            or expected_generation < 0
        ):
            raise ContractError("invalid replacement vector snapshot")
        if len({item.id for item in artifacts}) != len(artifacts):
            raise ContractError("duplicate vector lineage in replacement")
        if sum(item.vector.space.dimensions for item in artifacts) > _MAX_COMPONENTS:
            raise ContractError("exact index generation exceeds its component budget")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if expected_generation != self.generation:
                raise ContractError("stale vector generation")
            tombstones = self.revocations.snapshot()
            self._db.execute("DELETE FROM vector_records")
            self._db.execute("DELETE FROM vector_spaces")
            for item in artifacts:
                if dependencies(item) & tombstones:
                    raise PermissionError("revoked vector dependency")
                access.require(item.source, item.input_sha256, RightsAction.EDIT)
                space = item.vector.space
                access.require_model(space.pin, item.source)
                self._db.execute(
                    "INSERT OR IGNORE INTO vector_spaces VALUES (?,?)",
                    (space.fingerprint, self._space_wire(space)),
                )
                payload = item.to_wire()
                del payload["vector"]["space"], payload["vector"]["values"]
                values = pack(f"<{space.dimensions}d", *item.vector.values)
                payload["vector_sha256"] = sha256(values).hexdigest()
                self._db.execute(
                    "INSERT INTO vector_records VALUES (?,?,?,?)",
                    (
                        item.id,
                        space.fingerprint,
                        json.dumps(payload, sort_keys=True),
                        values,
                    ),
                )
            if tombstones != self.revocations.snapshot():
                raise PermissionError("vector revocation ledger changed during reindex")
            self._db.execute("UPDATE current_vectors SET generation=generation+1 WHERE id=1")
            return self.generation

    def prune_revoked(self):
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            tombstones = self.revocations.snapshot()
            revoked = [(row.id,) for row in self._rows() if dependencies(row) & tombstones]
            if revoked:
                self._db.executemany("DELETE FROM vector_records WHERE id=?", revoked)
                self._db.execute(
                    "DELETE FROM vector_spaces WHERE fingerprint NOT IN (SELECT space FROM vector_records)"
                )
                self._db.execute("UPDATE current_vectors SET generation=generation+1 WHERE id=1")
            return len(revoked)

    def current(self, snapshot: Snapshot):
        return (
            snapshot.generation == self.generation
            and snapshot.tombstones == self.revocations.snapshot()
        )

    def guard(self):
        """Pin generation and withdrawal state for queries that need no vectors."""
        return Snapshot(self.generation, self.revocations.snapshot(), ())

    def eligible(self, access: Access, *, public=True):
        if not isinstance(access, Access) or type(public) is not bool:
            raise ContractError("vector access requires an explicit authorization policy")
        with self._db:
            self._db.execute("BEGIN")
            generation = self.generation
            tombstones = self.revocations.snapshot()
            records = []
            for item in self._rows():
                if dependencies(item) & tombstones or (public and not public_source(item.source)):
                    continue
                try:
                    access.require(item.source, item.input_sha256, RightsAction.EDIT)
                    access.require_model(item.vector.space.pin, item.source)
                except PermissionError:
                    continue
                records.append(item)
        snapshot = Snapshot(generation, tombstones, tuple(records))
        if not self.current(snapshot):
            raise PermissionError("vector authorization changed during read")
        return snapshot

    def search(self, query, access: Access, *, public=True, limit=10, candidate_budget=None):
        snapshot = self.eligible(access, public=public)
        hits = neighbors(query, snapshot.records, limit=limit, candidate_budget=candidate_budget)
        for hit in hits:
            item = hit.artifact
            access.require(item.source, item.input_sha256, RightsAction.EDIT)
            access.require_model(item.vector.space.pin, item.source)
        if not self.current(snapshot):
            raise PermissionError("vector authorization changed during ranking")
        return hits
