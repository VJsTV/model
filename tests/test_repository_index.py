import json
from pathlib import Path
import tempfile
import unittest

from vjstv.repo import ManifestEntry, Node, RepositoryIndex, RepositorySnapshot
from vjstv.repo.snapshot import MAX_BLOB, sha256

FIXTURE = Path(__file__).parent / "fixtures" / "engineering_repository_v1.json"


class RepositoryIndexTests(unittest.TestCase):
    def setUp(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.repository = fixture["repository"]
        self.head = self.first = fixture["revision"]
        self.second = fixture["next_revision"]
        self.files = {path: text.encode() for path, text in fixture["files"].items()}
        self.changes = fixture["changes"]
        self.denied = set()
        self.reads = []
        self.index = RepositoryIndex(":memory:", self.repository, current_revision=lambda: self.head,
                                     allowed=lambda rev, path: (rev, path) not in self.denied)
        self.addCleanup(self.index.close)

    def snapshot(self, extra=()):
        entries = [ManifestEntry(path, sha256(body), len(body)) for path, body in self.files.items()]
        return RepositorySnapshot(self.repository, self.head, (*entries, *extra))

    def read(self, entry):
        self.reads.append(entry.path)
        return self.files[entry.path]

    def ingest(self, extra=()):
        return self.index.ingest(self.snapshot(extra), self.read)

    def advance(self):
        self.head = self.second
        for path, text in self.changes.items():
            if text is None:
                self.files.pop(path)
            else:
                self.files[path] = text.encode()
        self.reads.clear()

    def test_graph_and_exact_citations(self):
        self.ingest()
        route = Node("route", "worker/index.js", "GET /api/stream/status")
        handler = Node("symbol", "worker/status.js", "handleStreamStatus")
        route_edges = self.index.impact(route)
        self.assertIn(("handled_by", handler), {(edge.relationship, edge.target) for edge in route_edges})
        self.assertIn(("test_requests", "tests/status.test.mjs"),
                      {(edge.relationship, edge.source.path) for edge in route_edges})
        self.assertIn(("calls_guard", "worker/guards.js"),
                      {(edge.relationship, edge.target.path) for edge in self.index.impact(handler)})
        hit, = self.index.find(symbol="handleStreamStatus")
        self.assertEqual(hit.citation.first_line, 2)
        self.assertEqual(hit.citation.last_line, 5)
        blob = self.files[hit.citation.path]
        self.assertEqual(hit.text.encode(), b"".join(blob.splitlines(keepends=True)[1:5]))
        self.assertEqual(hit.citation.blob_digest, sha256(blob))
        self.assertEqual(hit.citation.revision, self.first)
        self.assertIn(hit, self.index.find(path=hit.citation.path, blob_digest=sha256(blob), lines=(4, 4)))
        self.assertFalse(self.index.find(path=hit.citation.path, symbol=hit.citation.symbol, lines=(6, 6)))
        self.assertIn(hit, self.index.find(blob_digest=sha256(blob)))
        with self.assertRaises(ValueError):
            self.index.find(lines=(4, 4))
        self.assertEqual(self.index.lookup(hit.citation.evidence_id), (hit.citation.as_evidence(), hit.text))
        self.assertTrue(all(edge.citation.revision == self.first for edge in self.index.graph()))
        guard_edges = self.index.impact(Node("file", "worker/guards.js"))
        self.assertEqual([edge.target.symbol for edge in guard_edges if edge.relationship == "owned_by"],
                         ["@synthetic/security"])
        self.assertIn("test_imports", {edge.relationship for edge in self.index.impact(handler)})

    def test_languages_collections_and_malformed_fallback(self):
        self.ingest()
        for symbol, path in {"Builder.run": "tools/build.py", "SyntheticGenerator": "_plugins/generator.rb",
                             "collections.projects": "_config.yml", "projects": "search.json",
                             "layout": "projects/index.html"}.items():
            self.assertTrue(self.index.find(path=path, symbol=symbol), (path, symbol))
        self.assertEqual({hit.citation.path for hit in self.index.find(symbol="slug")},
                         {"_projects/alpha.md", "_projects/bravo.md"})
        fallback, = self.index.find("retained fallback")
        self.assertEqual(fallback.citation.kind, "text")
        graph = {(edge.source.path, edge.relationship, edge.target.path) for edge in self.index.graph()}
        self.assertTrue({
            ("tools/build.py", "imports", "tools/state.py"),
            ("_plugins/generator.rb", "imports", "_plugins/helper.rb"),
            ("projects/index.html", "uses_layout", "_layouts/collection.html"),
            ("_layouts/collection.html", "uses_include", "_includes/projects.html"),
            ("_includes/projects.html", "reads_collection", "_config.yml"),
            ("_config.yml", "contains_source", "_projects/alpha.md"),
        }.issubset(graph))
        self.assertTrue(self.index.find("old router served playback proof"))
        self.assertFalse(any(edge.citation.path == "README.md" for edge in self.index.graph()))

    def test_exclusion_before_read_and_literal_query(self):
        report = self.ingest((ManifestEntry("oversized.js", "0" * 64, MAX_BLOB + 1),
                              ManifestEntry("image.png", "0" * 64, 500),
                              ManifestEntry("linked.js", "0" * 64, 12, "120000")))
        self.assertEqual(report.excluded_files, 7)
        for path in ("oversized.js", "image.png", "linked.js", "_site/index.html", "audit/latest.json",
                     "private/notes.md", "worker/client-secret.json"):
            self.assertNotIn(path, self.reads)
            self.assertFalse(self.index.find(path=path))
        self.assertFalse(self.index.find('" OR *'))

    def test_incremental_replay_rename_deletion_and_historical_search(self):
        self.ingest()
        old, = self.index.find(symbol="removedSymbol")
        self.reads.clear()
        self.assertTrue(self.ingest().replayed)
        self.assertEqual(self.reads, [])
        self.advance()
        self.assertFalse(self.index.find("Heartbeat"))
        self.assertEqual(self.ingest().new_blobs, 2)
        self.assertEqual(set(self.reads), {"worker/index.js", "worker/status-handler.js"})
        self.assertFalse(self.index.find(symbol="removedSymbol"))
        self.assertFalse(self.index.find(path="worker/status.js"))
        self.assertIsNone(self.index.lookup(old.citation.evidence_id))
        self.assertEqual(self.index.cite(old.citation.evidence_id, revision=self.first), old)
        current, = self.index.find(symbol="handleStreamStatus")
        self.assertEqual(current.citation.path, "worker/status-handler.js")
        self.assertEqual(current.citation.revision, self.second)
        self.denied.add((self.first, old.citation.path))
        self.assertIsNone(self.index.cite(old.citation.evidence_id, revision=self.first))

    def test_reuses_blob_on_pure_rename(self):
        self.ingest()
        self.head = self.second
        old = self.index.find(symbol="Builder.run", revision=self.first)[0]
        self.files["tools/generator.py"] = self.files.pop("tools/build.py")
        self.reads.clear()
        self.assertEqual(self.ingest().new_blobs, 0)
        self.assertEqual(self.reads, [])
        new, = self.index.find(symbol="Builder.run")
        self.assertEqual(new.citation.blob_digest, old.citation.blob_digest)
        self.assertNotEqual(new.citation.evidence_id, old.citation.evidence_id)

    def test_atomic_failure_and_drift(self):
        self.ingest()
        self.files["new.py"] = b"def fixture(): pass\n"
        with self.assertRaisesRegex(ValueError, "manifest drift"):
            self.ingest()
        self.advance()
        reader = self.read

        def interrupted(entry):
            if entry.path == "worker/status-handler.js":
                raise OSError("fixture interrupted")
            return reader(entry)

        with self.assertRaises(OSError):
            self.index.ingest(self.snapshot(), interrupted)
        self.assertFalse(self.index.find(symbol="fixture"))
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.index.ingest(self.snapshot(), lambda _: b"tampered")
        self.assertEqual(self.ingest().new_blobs, 3)

    def test_admission_rechecked_before_exposing_snippets_or_graph(self):
        self.ingest()
        hit, = self.index.find(symbol="handleStreamStatus")
        self.denied.add((self.first, "worker/status.js"))
        self.assertFalse(self.index.find(symbol="handleStreamStatus"))
        self.assertIsNone(self.index.lookup(hit.citation.evidence_id))
        self.assertTrue(all(edge.source.path != "worker/status.js" and edge.target.path != "worker/status.js"
                            for edge in self.index.graph()))
        self.reads.clear()
        with self.assertRaises(PermissionError):
            self.ingest()
        self.assertEqual(self.reads, [])

    def test_live_revision_wins_after_database_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.sqlite"
            args = dict(current_revision=lambda: self.head, allowed=lambda *_: True)
            stored = RepositoryIndex(path, self.repository, **args)
            stored.ingest(self.snapshot(), self.read)
            stored.close()
            self.head = self.second
            restored = RepositoryIndex(path, self.repository, **args)
            try:
                self.assertFalse(restored.find(symbol="handleStreamStatus"))
                self.assertFalse(restored.graph())
                self.assertTrue(restored.find(symbol="handleStreamStatus", revision=self.first))
            finally:
                restored.close()

    def test_manifest_wire_validation(self):
        entry = {"path": "test.py", "blob_digest": "0" * 64, "size": 1, "mode": "100644"}
        raw = {"schema_version": "1", "repository": self.repository, "revision": self.first, "files": [entry]}
        self.assertEqual(RepositorySnapshot.parse(raw).files[0].path, "test.py")
        for invalid in ({**raw, "schema_version": "2"}, {**raw, "files": [entry, entry]},
                        {**raw, "files": [{**entry, "path": "../escape.py"}]}):
            with self.assertRaises(ValueError):
                RepositorySnapshot.parse(invalid)

    def test_comments_strings_and_binary_are_inert(self):
        self.files["worker/comments.js"] = (b"/*\nexport function fake() {}\n"
            b"'/api/fake': {GET: fake},\n*/\nconst notes = `\nfunction hidden() {}\n`;\n"
            b"export function actual() { return 'function bogus()'; }\n")
        self.files["bad.json"] = b"{\"duplicate\": 1, \"duplicate\": 2}\n"
        self.files["binary.py"] = b"\x00bad\n"
        with self.assertRaisesRegex(ValueError, "binary"):
            self.ingest()
        self.files.pop("binary.py")
        self.ingest()
        for symbol in ("fake", "hidden", "bogus", "duplicate", "GET /api/fake"):
            self.assertFalse(self.index.find(symbol=symbol))
        self.assertEqual(len(self.index.find(symbol="actual")), 1)

    def test_file_router_uses_declared_http_method(self):
        path = "functions/api/stream/by-file.js"
        self.files[path] = b"export async function onRequestGet(context) { return context.fixture; }\n"
        self.ingest()
        route = Node("route", path, "GET /api/stream/by-file")
        edge, = self.index.impact(route)
        self.assertEqual(edge.target, Node("symbol", path, "onRequestGet"))
        self.assertEqual(edge.citation.first_line, 1)

    def test_bounded_fallback_keeps_following_lines_and_rejects_mixed_yaml_indent(self):
        self.files["notes.txt"] = b"before\n" + b"x" * 9000 + b"\nkept after long line\n"
        self.files["_config.yml"] = b"collections:\n   projects:\n  breaks_indentation:\n"
        self.ingest()
        hit, = self.index.find("kept after long line")
        self.assertEqual((hit.citation.first_line, hit.citation.last_line), (3, 3))
        self.assertFalse(self.index.find(symbol="collections.projects"))
        self.assertFalse(any(edge.relationship == "reads_collection" for edge in self.index.graph()))

    def test_exact_crlf_spans(self):
        self.files["tools/crlf.py"] = b"\r\ndef exact():\r\n    return 1\r\n"
        self.ingest()
        hit, = self.index.find(symbol="exact")
        self.assertEqual(hit.text, "def exact():\r\n    return 1\r\n")
