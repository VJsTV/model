"""Local SQLite FTS5 evidence lookup; never fetches or executes source material."""
from __future__ import annotations
import sqlite3
from typing import Protocol
from .contracts import EvidenceRef, Visibility


class EvidenceLookup(Protocol):
    def lookup(self, evidence_id: str) -> tuple[EvidenceRef, str] | None: ...


def literal_fts_phrase(text: str) -> str:
    """Treat user input as a literal phrase instead of FTS query syntax."""
    return '"' + text.replace('"', '""') + '"'


class EvidenceIndex:
    def __init__(self, path: str = ":memory:") -> None:
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS evidence (id TEXT PRIMARY KEY, rev TEXT NOT NULL, locator TEXT NOT NULL, classification TEXT NOT NULL, reviewed INTEGER NOT NULL, content TEXT NOT NULL)")
        self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts USING fts5(id UNINDEXED, content)")

    def upsert(self, ref: EvidenceRef, content: str) -> None:
        if ref.classification is not Visibility.PUBLIC or not ref.reviewed:
            raise PermissionError("only reviewed public fixture evidence may be indexed")
        if not isinstance(content, str) or not content or len(content) > 10000:
            raise ValueError("invalid evidence content")
        with self.db:
            self.db.execute("DELETE FROM evidence_fts WHERE id = ?", (ref.evidence_id,))
            self.db.execute("INSERT OR REPLACE INTO evidence VALUES (?, ?, ?, ?, ?, ?)", (ref.evidence_id, ref.source_revision, ref.locator, ref.classification.value, int(ref.reviewed), content))
            self.db.execute("INSERT INTO evidence_fts (id, content) VALUES (?, ?)", (ref.evidence_id, content))

    def remove(self, evidence_id: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM evidence WHERE id = ?", (evidence_id,))
            self.db.execute("DELETE FROM evidence_fts WHERE id = ?", (evidence_id,))

    def lookup(self, evidence_id: str) -> tuple[EvidenceRef, str] | None:
        r = self.db.execute("SELECT id, rev, locator, classification, reviewed, content FROM evidence WHERE id = ?", (evidence_id,)).fetchone()
        if not r:
            return None
        return (EvidenceRef(r[0], r[1], r[2], Visibility(r[3]), bool(r[4])), r[5])

    def search(self, text: str, limit: int = 5) -> list[tuple[EvidenceRef, str]]:
        if not isinstance(text, str) or not text.strip() or not 1 <= limit <= 20:
            return []
        phrase = literal_fts_phrase(text)
        try:
            ids = [row[0] for row in self.db.execute("SELECT id FROM evidence_fts WHERE evidence_fts MATCH ? LIMIT ?", (phrase, limit))]
        except sqlite3.OperationalError:
            return []
        return [v for i in ids if (v := self.lookup(i)) is not None]

    def close(self) -> None:
        self.db.close()
