"""Regression cases for cited frontend, runtime and symbol relationships."""

from hashlib import sha256
import unittest
from unittest.mock import Mock, patch

from vjstv.ci.diagnostics import Diagnostic, Run
from vjstv.ci.impact import plan_impact
from vjstv.repo import ManifestEntry, Node, RepositoryIndex, RepositorySnapshot
from vjstv.repo.snapshot import source_language
from vjstv.repo.source import analyze


REVISION = "d" * 40
REPOSITORY = "Fixture/website"
FILES = {
    "live/index.html": """<!-- <script src="/assets/not-admitted.js"></script> -->
<link rel="stylesheet" href="/assets/css/channels.css">
<script src="/assets/js/status.js"></script>
<form method="post" action="/api/stream/status"></form>
<script type="module">fetch('/api/stream/status')</script>
""",
    "assets/css/channels.css": '@import "theme.css";\n/* @import "hidden.css"; */\n',
    "assets/css/theme.css": ":focus-visible { outline: solid; }\n",
    "assets/js/status.js": "fetch('/api/stream/status');\n// fetch('/api/hidden');\n",
    "worker/index.js": """import { status } from '../functions/api/stream/status.js';
const routes = {
  '/api/stream/status': { GET: status },
};
""",
    "functions/api/stream/status.js": """import { sample } from '../../shared/playback.js';
export function status() {
  return sample();
}
""",
    "functions/shared/playback.js": "export function sample() { return false; }\n",
    "native/src/lib.rs": "mod display;\npub fn advance() -> bool { display::ready() }\n",
    "native/src/display.rs": "pub fn ready() -> bool { true }\n",
    "api/read.py": "from .clock import fresh as recent\ndef status():\n    return recent()\n",
    "api/clock.py": "def fresh():\n    return True\n",
    "tests/test_channel.py": "from api.read import status\ndef test_channel():\n    assert status()\n",
    "wrangler.jsonc": '{\n  // Synthetic worker\n  "main": "worker/index.js",\n  "assets": {"directory": "_site"},\n}\n',
    "_config.yml": "destination: _site\n",
    ".replit": 'run = "node worker/index.js"\n',
    "compose.yml": "services:\n  scheduler:\n    command: python3 api/read.py\n",
    "assets/media/private.png": "skipped input",
}


class SourceGraphTests(unittest.TestCase):
    def setUp(self):
        self.body = {path: text.encode() for path, text in FILES.items()}
        self.entries = tuple(ManifestEntry(path, sha256(body).hexdigest(), len(body)) for path, body in self.body.items())
        self.snapshot = RepositorySnapshot(REPOSITORY, REVISION, self.entries)
        self.denied = set()
        self.index = RepositoryIndex(":memory:", REPOSITORY, current_revision=lambda: REVISION,
                                     allowed=lambda _, path: path not in self.denied)
        self.addCleanup(self.index.close)

    def test_graph_crosses_frontend_worker_and_handler_with_exact_citations(self):
        read = Mock(side_effect=lambda entry: self.body[entry.path])
        scan = self.index.ingest(self.snapshot, read)
        self.assertEqual(scan.excluded_files, 1)
        self.assertNotIn("assets/media/private.png", {args[0].path for args, _ in read.call_args_list})
        graph = self.index.graph()
        channel_routes = self.index.impact(Node("route", "worker/index.js", "GET /api/stream/status"))
        self.assertEqual({edge.source.path for edge in channel_routes if edge.relationship == "requests_api"},
                         {"live/index.html", "assets/js/status.js"})
        keys = {(edge.source.path, edge.relationship, edge.target.path) for edge in graph}
        self.assertTrue({
            ("live/index.html", "loads_script", "assets/js/status.js"),
            ("live/index.html", "loads_stylesheet", "assets/css/channels.css"),
            ("assets/css/channels.css", "imports", "assets/css/theme.css"),
            ("worker/index.js", "handled_by", "functions/api/stream/status.js"),
            ("functions/api/stream/status.js", "calls", "functions/shared/playback.js"),
            ("wrangler.jsonc", "configures_entrypoint", "worker/index.js"),
            ("wrangler.jsonc", "configures_output", "_site"),
            ("_config.yml", "configures_output", "_site"),
            (".replit", "configures_entrypoint", "worker/index.js"),
            ("compose.yml", "configures_entrypoint", "api/read.py"),
            ("native/src/lib.rs", "calls", "native/src/display.rs"),
            ("api/read.py", "calls", "api/clock.py"),
            ("tests/test_channel.py", "calls", "api/read.py"),
        } <= keys)
        for edge in graph:
            hit = self.index.cite(edge.citation.evidence_id)
            self.assertEqual(hit.citation.revision, REVISION)
            self.assertEqual(hit.citation.blob_digest, sha256(self.body[hit.citation.path]).hexdigest())
        [inline] = [edge for edge in channel_routes if edge.source.path == "live/index.html"]
        self.assertEqual(inline.citation.first_line, 5)
        self.denied.add("assets/js/status.js")
        self.assertFalse(any("assets/js/status.js" in {edge.source.path, edge.target.path}
                             for edge in self.index.graph()))

    def test_impact_follows_runtime_calls_and_browser_requests(self):
        self.index.ingest(self.snapshot, lambda entry: self.body[entry.path])
        run = Run(REPOSITORY, REVISION, "local_fixture", "run", "fixture", "tests", "repository_tests",
                  "failure", 1, None, None)
        diagnostic = Diagnostic(run, "missing", ())
        scope = plan_impact(diagnostic, self.index, ("functions/shared/playback.js",))
        self.assertTrue({"worker/index.js", "live/index.html", "assets/js/status.js", "wrangler.jsonc"}
                        <= set(scope.affected_paths))
        self.assertTrue(all(check["state"] == "not_run" for check in scope.to_wire()["checks"]))
        self.assertEqual(next(edge.to_wire()["target"]["kind"] for edge in self.index.graph()
                              if edge.relationship == "configures_output"), "build_output")

    def test_old_snapshot_can_replay_and_preserve_existing_evidence(self):
        # Build the stored v1 layout using the earlier classifier and no new parsed references.
        def old_language(path):
            return None if source_language(path) in {"rust", "css", "toml", "jsonc"} else source_language(path)

        def old_analyze(language, text):
            spans, refs = analyze(language, text)
            return spans, [ref for ref in refs if ref.kind not in {"python_call", "js_call"}]

        read = Mock(side_effect=lambda entry: self.body[entry.path])
        with patch("vjstv.repo._ANALYSIS_VERSION", 1), patch("vjstv.repo.snapshot.source_language", old_language), patch(
                "vjstv.repo.analyze", old_analyze):
            self.index.ingest(self.snapshot, read)
        [prior] = self.index.find(symbol="status", path="api/read.py")
        with self.assertRaisesRegex(ValueError, "reviewed manifest"):
            self.index.ingest(self.snapshot, lambda _: b"changed")
        self.assertFalse(any(edge.relationship == "calls" for edge in self.index.graph()))
        self.index.ingest(self.snapshot, read)
        self.assertEqual(self.index.cite(prior.citation.evidence_id), prior)
        self.assertTrue(any(edge.relationship == "calls" for edge in self.index.graph()))
        read.reset_mock()
        self.assertTrue(self.index.ingest(self.snapshot, read).replayed)
        read.assert_not_called()

    def test_multiline_worker_dispatch_keeps_default_separate_from_explicit_methods(self):
        text = """
import {
  view as viewChannel,
  preflight,
} from './channel.js';
const routes = {
  "/api/channel": {
    GET: viewChannel,
    OPTIONS: preflight,
  },
  "/api/feed": { default: viewChannel },
  "/api/ambiguous": { GET: viewChannel, GET: preflight },
};
"""
        spans, refs = analyze("javascript", text)
        self.assertEqual([(ref.subject, ref.target, ref.line) for ref in refs if ref.kind == "route"],
                         [("GET /api/channel", "viewChannel", 8), ("OPTIONS /api/channel", "preflight", 9),
                          ("ANY /api/feed", "viewChannel", 11)])
        self.assertIn(("GET /api/channel", 7, 8), {(span.symbol, span.first, span.last) for span in spans})
        self.assertEqual({ref.subject for ref in refs if ref.kind == "js_binding"}, {"viewChannel", "preflight"})

    def test_ambiguous_and_shadowed_calls_do_not_create_speculative_edges(self):
        text = """from .clock import fresh as check
def outside(check):
    return check()
def nested():
    def check():
        return False
    return check()
"""
        _, refs = analyze("python", text)
        self.assertFalse(any(ref.kind == "python_call" for ref in refs))
        self.assertEqual(analyze("jsonc", '{"main": "a.js", "main": "b.js"}')[1], [])
        self.assertIsNone(source_language("assets/private/script.js"))
        self.assertIsNone(source_language("vendor/build/app.css"))
