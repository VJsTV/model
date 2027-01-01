"""Local SQLite FTS5 index of admitted, commit-pinned repository snapshots."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
import json
from os import PathLike
import sqlite3

from ..contracts import EvidenceRef, Visibility, opaque_id
from ..index import literal_fts_phrase
from .graph import Edge, Node, build_graph
from .snapshot import (
    DIGEST, REPOSITORY, REVISION, ManifestEntry, RepositorySnapshot, require_match, sha256, source_language,
)
from .source import Reference, analyze, chunks

_ANALYSIS_VERSION = 2
_DDL = """
CREATE TABLE IF NOT EXISTS repo_snapshot (
    repository TEXT NOT NULL, revision TEXT NOT NULL, manifest_digest TEXT NOT NULL,
    PRIMARY KEY (repository, revision)
);
CREATE TABLE IF NOT EXISTS repo_snapshot_analysis (
    repository TEXT NOT NULL, revision TEXT NOT NULL, version INTEGER NOT NULL,
    PRIMARY KEY (repository, revision),
    FOREIGN KEY (repository, revision) REFERENCES repo_snapshot(repository, revision)
);
CREATE TABLE IF NOT EXISTS repo_blob_analysis (
    blob INTEGER PRIMARY KEY REFERENCES repo_blob(id), version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS repo_blob (
    id INTEGER PRIMARY KEY, digest TEXT NOT NULL, language TEXT NOT NULL,
    size INTEGER NOT NULL, refs TEXT NOT NULL, UNIQUE (digest, language)
);
CREATE TABLE IF NOT EXISTS repo_unit (
    id INTEGER PRIMARY KEY, blob INTEGER NOT NULL REFERENCES repo_blob(id),
    kind TEXT NOT NULL, symbol TEXT NOT NULL, first INTEGER NOT NULL, last INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS repo_unit_blob ON repo_unit(blob, kind, symbol);
CREATE VIRTUAL TABLE IF NOT EXISTS repo_fts USING fts5(symbol, text, content='repo_unit', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS repo_unit_insert AFTER INSERT ON repo_unit BEGIN
    INSERT INTO repo_fts(rowid, symbol, text) VALUES (new.id, new.symbol, new.text);
END;
CREATE TABLE IF NOT EXISTS repo_file (
    repository TEXT NOT NULL, revision TEXT NOT NULL, path TEXT NOT NULL,
    blob INTEGER NOT NULL REFERENCES repo_blob(id), PRIMARY KEY (repository, revision, path),
    FOREIGN KEY (repository, revision) REFERENCES repo_snapshot(repository, revision)
);
CREATE INDEX IF NOT EXISTS repo_file_blob ON repo_file(blob, repository, revision);
CREATE TABLE IF NOT EXISTS repo_citation (
    id TEXT PRIMARY KEY, repository TEXT NOT NULL, revision TEXT NOT NULL, path TEXT NOT NULL,
    unit INTEGER NOT NULL REFERENCES repo_unit(id),
    FOREIGN KEY (repository, revision, path) REFERENCES repo_file(repository, revision, path)
);
CREATE INDEX IF NOT EXISTS repo_citation_revision ON repo_citation(repository, revision, path);
"""
_ROWS = """SELECT c.id, c.repository, c.revision, c.path, b.digest, b.language,
                    u.kind, u.symbol, u.first, u.last, u.id
           FROM repo_citation c JOIN repo_unit u ON u.id = c.unit
           JOIN repo_blob b ON b.id = u.blob"""


def _encoded(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True, slots=True)
class SourceCitation:
    evidence_id: str
    repository: str
    revision: str
    path: str
    blob_digest: str
    language: str
    kind: str
    symbol: str
    first_line: int
    last_line: int

    def as_evidence(self) -> EvidenceRef:
        return EvidenceRef(self.evidence_id, self.revision,
                           f"{self.repository}/{self.path}#L{self.first_line}-L{self.last_line}",
                           Visibility.PUBLIC, True)

    def to_wire(self) -> dict:
        return {"schema_version": "1", **asdict(self)}


@dataclass(frozen=True, slots=True)
class SourceHit:
    citation: SourceCitation
    text: str


@dataclass(frozen=True, slots=True)
class ScanResult:
    indexed_files: int
    excluded_files: int
    new_blobs: int
    replayed: bool


class RepositoryIndex:
    """Scope reads to one repository and a live, independent source authority."""

    def __init__(self, path: str | PathLike, repository: str, *,
                 current_revision: Callable[[], str],
                 allowed: Callable[[str, str], bool]) -> None:
        require_match(REPOSITORY, repository, "invalid repository name")
        self.repository = repository
        self.current_revision = current_revision
        self.allowed = allowed
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(_DDL)

    def close(self) -> None:
        self.db.close()

    def _permit(self, revision: str, path: str) -> bool:
        try:
            return self.allowed(revision, path) is True
        except Exception:
            return False

    def _head(self) -> str | None:
        try:
            revision = self.current_revision()
            require_match(REVISION, revision, "invalid current source revision")
        except Exception:
            return None
        return revision

    def _scan_blob(self, entry: ManifestEntry, language: str, read: Callable[[ManifestEntry], bytes],
                   blob_id: int | None = None) -> int:
        data = read(entry)
        if type(data) is not bytes or len(data) != entry.size or sha256(data) != entry.blob_digest:
            raise ValueError("blob does not match the reviewed manifest")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("selected source is not UTF-8") from exc
        if any(ord(char) < 32 and char not in "\r\n\t" for char in text):
            raise ValueError("selected source contains binary controls")
        if "\r" in text.replace("\r\n", ""):
            raise ValueError("selected source contains bare carriage returns")
        spans, refs = analyze(language, text.replace("\r\n", "\n"))
        encoded = _encoded([asdict(ref) for ref in refs])
        if blob_id is None:
            cursor = self.db.execute("INSERT INTO repo_blob(digest, language, size, refs) VALUES (?, ?, ?, ?)",
                                     (entry.blob_digest, language, entry.size, encoded))
            blob_id = cursor.lastrowid
        else:
            self.db.execute("UPDATE repo_blob SET refs=? WHERE id=?", (encoded, blob_id))
        existing = set(self.db.execute("SELECT kind, symbol, first, last FROM repo_unit WHERE blob=?", (blob_id,)))
        for span, part in chunks(text, spans, refs):
            unit = (span.kind, span.symbol, span.first, span.last)
            if unit not in existing:
                self.db.execute("INSERT INTO repo_unit(blob,kind,symbol,first,last,text) VALUES (?,?,?,?,?,?)",
                                (blob_id, *unit, part))
                existing.add(unit)
        self.db.execute("INSERT OR REPLACE INTO repo_blob_analysis VALUES (?, ?)", (blob_id, _ANALYSIS_VERSION))
        return blob_id

    def ingest(self, snapshot: RepositorySnapshot, read: Callable[[ManifestEntry], bytes]) -> ScanResult:
        """Admit an immutable selection. The trusted reader serves the named commit offline."""
        if snapshot.repository != self.repository or snapshot.revision != self._head():
            raise PermissionError("manifest is outside the current repository scope")
        ordered = sorted(snapshot.files, key=lambda entry: entry.path)
        selected = [(entry, language) for entry in ordered if (language := entry.language)]
        if any(not self._permit(snapshot.revision, entry.path) for entry, _ in selected):
            raise PermissionError("source selection lacks current admission")
        fingerprint = sha256(_encoded([asdict(entry) for entry in ordered]))
        indexed = len(selected)
        excluded = len(ordered) - indexed
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            key = (self.repository, snapshot.revision)
            previous = self.db.execute("""SELECT s.manifest_digest, a.version FROM repo_snapshot s
                LEFT JOIN repo_snapshot_analysis a USING(repository, revision)
                WHERE s.repository=? AND s.revision=?""", key).fetchone()
            if previous:
                if previous[0] != fingerprint:
                    raise ValueError("manifest drift for an indexed revision")
                if previous[1] == _ANALYSIS_VERSION:
                    return ScanResult(indexed, excluded, 0, True)
            else:
                self.db.execute("INSERT INTO repo_snapshot VALUES (?, ?, ?)", (*key, fingerprint))
            new_blobs = 0
            for entry, language in selected:
                prior = self.db.execute("""SELECT b.id, b.size, a.version FROM repo_blob b
                    LEFT JOIN repo_blob_analysis a ON a.blob=b.id WHERE b.digest=? AND b.language=?""",
                                        (entry.blob_digest, language)).fetchone()
                if prior:
                    blob_id, size, version = prior
                    if size != entry.size:
                        raise ValueError("blob size does not match the reviewed manifest")
                    if version != _ANALYSIS_VERSION:
                        self._scan_blob(entry, language, read, blob_id)
                else:
                    blob_id = self._scan_blob(entry, language, read)
                    new_blobs += 1
                self.db.execute("INSERT OR IGNORE INTO repo_file VALUES (?, ?, ?, ?)", (*key, entry.path, blob_id))
                units = self.db.execute("SELECT id, kind, symbol, first, last FROM repo_unit WHERE blob=?", (blob_id,))
                self.db.executemany("INSERT OR IGNORE INTO repo_citation VALUES (?, ?, ?, ?, ?)", (
                    ("repo:" + sha256(_encoded([*key, entry.path, entry.blob_digest, *unit[1:]])),
                     *key, entry.path, unit[0]) for unit in units
                ))
            if snapshot.revision != self._head() or any(not self._permit(snapshot.revision, entry.path)
                                                         for entry, _ in selected):
                raise PermissionError("source authority changed during ingestion")
            self.db.execute("INSERT OR REPLACE INTO repo_snapshot_analysis VALUES (?, ?, ?)", (*key, _ANALYSIS_VERSION))
            return ScanResult(indexed, excluded, new_blobs, False)

    def _hits(self, rows: Iterator[tuple], limit: int) -> list[SourceHit]:
        hits = []
        admitted = {}
        for *fields, unit_id in rows:
            citation = SourceCitation(*fields)
            key = (citation.revision, citation.path)
            if key not in admitted:
                admitted[key] = self._permit(*key)
            if admitted[key]:
                (text,) = self.db.execute("SELECT text FROM repo_unit WHERE id=?", (unit_id,)).fetchone()
                hits.append(SourceHit(citation, text))
                if len(hits) == limit:
                    break
        return hits

    def find(self, query: str = "", *, path: str | None = None, symbol: str | None = None,
             blob_digest: str | None = None, lines: tuple[int, int] | None = None,
             revision: str | None = None, limit: int = 10) -> tuple[SourceHit, ...]:
        """Find excerpts by phrase or source coordinates. Explicit revisions select history."""
        if (not isinstance(query, str) or len(query) > 256 or "\0" in query
                or type(limit) is not int or not 1 <= limit <= 100):
            raise ValueError("invalid source query")
        historical = revision is not None
        if historical:
            require_match(REVISION, revision, "invalid historical revision")
        else:
            revision = self._head()
            if revision is None:
                return ()
        if path is not None:
            source_language(path)
            if not self._permit(revision, path):
                return ()
        if symbol is not None and (not isinstance(symbol, str) or len(symbol) > 180):
            raise ValueError("invalid source symbol")
        if blob_digest is not None:
            require_match(DIGEST, blob_digest, "invalid search blob digest")
        if lines is not None and (path is None or not isinstance(lines, tuple) or len(lines) != 2
                                  or any(type(line) is not int for line in lines)
                                  or not 1 <= lines[0] <= lines[1] <= 999999999):
            raise ValueError("a line interval requires a path and positive ordered endpoints")
        if not query.strip() and path is None and not symbol and blob_digest is None:
            return ()
        sql = _ROWS
        params = [self.repository, revision]
        if query.strip():
            sql += " JOIN repo_fts ON repo_fts.rowid = u.id"
        sql += " WHERE c.repository=? AND c.revision=?"
        if path is not None:
            sql += " AND c.path=?"
            params.append(path)
        if symbol is not None:
            sql += " AND u.symbol=?"
            params.append(symbol)
        if blob_digest is not None:
            sql += " AND b.digest=?"
            params.append(blob_digest)
        if lines is not None:
            sql += " AND u.last>=? AND u.first<=?"
            params.extend(lines)
        if query.strip():
            sql += " AND repo_fts MATCH ?"
            params.append(literal_fts_phrase(query))
        sql += " ORDER BY CASE u.kind WHEN 'text' THEN 2 WHEN 'reference' THEN 1 ELSE 0 END"
        if query.strip():
            sql += ", bm25(repo_fts, 2.0, 1.0)"
        sql += ", c.path, u.first, u.last, u.symbol, c.id"
        hits = self._hits(self.db.execute(sql, params), limit)
        return tuple(hits) if historical or revision == self._head() else ()

    def cite(self, evidence_id: str, *, revision: str | None = None) -> SourceHit | None:
        opaque_id(evidence_id, "evidence ID")
        historical = revision is not None
        if historical:
            require_match(REVISION, revision, "invalid historical revision")
        else:
            revision = self._head()
            if revision is None:
                return None
        rows = self.db.execute(_ROWS + " WHERE c.repository=? AND c.revision=? AND c.id=?",
                               (self.repository, revision, evidence_id))
        hits = self._hits(rows, 1)
        return hits[0] if hits and (historical or revision == self._head()) else None

    def lookup(self, evidence_id: str) -> tuple[EvidenceRef, str] | None:
        hit = self.cite(evidence_id)
        if hit:
            return hit.citation.as_evidence(), hit.text
        return None

    def lookup_source(self, evidence_id: str) -> tuple[EvidenceRef, str] | None:
        hit = self.cite(evidence_id)
        if hit and hit.citation.language != "documentation":
            return hit.citation.as_evidence(), hit.text
        return None

    def lookup_historical(self, evidence_id: str, revision: str) -> tuple[EvidenceRef, str] | None:
        hit = self.cite(evidence_id, revision=revision)
        if hit:
            return hit.citation.as_evidence(), hit.text
        return None

    def _files(self, revision: str) -> dict[str, tuple[str, tuple[Reference, ...]]]:
        rows = self.db.execute("""SELECT f.path, b.language, b.refs FROM repo_file f
            JOIN repo_blob b ON b.id=f.blob WHERE f.repository=? AND f.revision=? ORDER BY f.path""",
                               (self.repository, revision))
        return {path: (language, tuple(Reference(**ref) for ref in json.loads(refs)))
                for path, language, refs in rows if self._permit(revision, path)}

    def graph(self, *, revision: str | None = None) -> tuple[Edge, ...]:
        """Read the source-derived dependency and ownership graph."""
        historical = revision is not None
        if historical:
            require_match(REVISION, revision, "invalid historical revision")
        else:
            revision = self._head()
            if revision is None:
                return ()
        files = self._files(revision)
        anchors = self.db.execute(_ROWS + " WHERE c.repository=? AND c.revision=? AND u.kind!='text'",
                                  (self.repository, revision))
        citations = [SourceCitation(*fields) for *fields, _ in anchors if fields[3] in files]
        graph = build_graph(files, citations)
        if (not historical and revision != self._head()
                or any(not self._permit(revision, path) for path in files)):
            return ()
        return graph

    def impact(self, node: Node, *, revision: str | None = None) -> tuple[Edge, ...]:
        """Return direct incoming and outgoing dependencies for a graph node."""
        return tuple(edge for edge in self.graph(revision=revision) if node in (edge.source, edge.target))
