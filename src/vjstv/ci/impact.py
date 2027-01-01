"""Map a diagnostic and changed paths to current source and scoped checks."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass

from ..repo import Edge, RepositoryIndex, SourceCitation
from ..repo.snapshot import source_language
from .diagnostics import Diagnostic

WORKFLOW_BASE = "33adaf75d7a64bd35b088840c5765b4d07af1e24"
WORKFLOW_PATH = ".github/workflows/security-quality.yml"

# Pinned workflow observation and optional offline checks remain separate evidence scopes.
_CHECKS = {
    "dependency_review": ("automated_ci", ("review dependency changes",)),
    "clean_build": ("automated_ci", ("provision Node 24 and Ruby 3.3 with Bundler cache", "npm ci --ignore-scripts",
                                       "JEKYLL_ENV=production bundle exec jekyll clean",
                                       "JEKYLL_ENV=production bundle exec jekyll build")),
    "repository_tests": ("automated_ci", ("npm test after a clean build",)),
    "browser_focus": ("optional_offline", ("inspect keyboard focus using a local rendered fixture",)),
    "api_fixture": ("optional_offline", ("replay a synthetic API response against the expected status",)),
}
_CAUSE_CHECKS = {
    "liquid_render_error": ("clean_build", "repository_tests"),
    "dependency_resolution": ("dependency_review", "clean_build", "repository_tests"),
    "stale_generated_output": ("clean_build", "repository_tests"),
    "focus_regression": ("clean_build", "browser_focus"),
    "api_fixture_assertion": ("repository_tests", "api_fixture"),
    "test_assertion": ("repository_tests",),
    "unclassified_failure": ("clean_build", "repository_tests"),
}
_RENDER_DIRS = ("_includes/", "_layouts/", "_plugins/", "_data/", "_projects/", "_site/")
_DEPS = frozenset({"Gemfile", "Gemfile.lock", "package.json", "package-lock.json", "_config.yml", "_config.yaml"})
_DEPENDENCY_EDGES = frozenset({"imports", "handled_by", "calls_guard", "test_imports", "test_requests", "uses_include",
                               "uses_layout", "uses_render", "reads_collection", "contains_source",
                               "calls", "requests_api", "loads_script", "loads_stylesheet", "configures_entrypoint"})
_MAX_PATHS = 72


@dataclass(frozen=True, slots=True)
class Impact:
    revision: str
    state: str
    changed_paths: tuple[str, ...]
    affected_paths: tuple[str, ...]
    affected_tests: tuple[str, ...]
    edges: tuple[Edge, ...]
    checks: tuple[str, ...]
    truncated: bool = False

    def to_wire(self) -> dict:
        return {
            "revision": self.revision, "state": self.state,
            "changed_paths": list(self.changed_paths), "affected_paths": list(self.affected_paths),
            "affected_tests": list(self.affected_tests), "truncated": self.truncated,
            "edges": [{"source": edge.source.path, "relationship": edge.relationship, "target": edge.target.path,
                       "citation": edge.citation.to_wire()} for edge in self.edges],
            "checks": [{"id": key, "scope": _CHECKS[key][0], "state": "not_run", "steps": list(_CHECKS[key][1])}
                       for key in self.checks],
            "workflow_reference": {"repository": "VJsTV/website", "revision": WORKFLOW_BASE, "path": WORKFLOW_PATH},
        }


def _current(index: RepositoryIndex, diagnostic: Diagnostic) -> bool:
    try:
        return index.repository == diagnostic.run.repository and index.current_revision() == diagnostic.run.revision
    except Exception:
        return False


def link_findings(diagnostic: Diagnostic, index: RepositoryIndex) -> tuple[tuple[SourceCitation, ...], ...]:
    """Resolve admitted source lines or test symbols at the run's active revision."""
    if diagnostic.artifact_state != "verified_digest" or not _current(index, diagnostic):
        return tuple(() for _ in diagnostic.findings)
    results = []
    for finding in diagnostic.findings:
        citations = []
        for place in finding.locations:
            options = index.find(path=place.path, symbol=place.test_symbol,
                                 lines=(place.first_line, place.first_line) if place.first_line else None, limit=1)
            if options and options[0].citation.revision == diagnostic.run.revision:
                citations.append(options[0].citation)
        results.append(tuple(dict.fromkeys(citations)))
    return tuple(results) if _current(index, diagnostic) else tuple(() for _ in diagnostic.findings)


def _check_for(path: str) -> set[str]:
    if path in _DEPS or path.startswith(".github/workflows/"):
        return {"dependency_review", "clean_build", "repository_tests"}
    if path.startswith(("functions/", "worker/", "api/")):
        return {"repository_tests", "api_fixture"}
    if path.startswith(_RENDER_DIRS) or path.endswith((".liquid", ".html", ".css")):
        return {"clean_build", "repository_tests"}
    if path.startswith("tests/"):
        return {"repository_tests"}
    return set()


def plan_impact(diagnostic: Diagnostic, index: RepositoryIndex, changed_paths: tuple[str, ...]) -> Impact:
    """Walk incoming dependency edges to find regressions suggested by the current snapshot."""
    if not isinstance(changed_paths, tuple) or not 1 <= len(changed_paths) <= 16:
        raise ValueError("a bounded changed path set is required")
    for path in changed_paths:
        source_language(path)
    changed = tuple(sorted(set(changed_paths)))
    revision = diagnostic.run.revision
    if not _current(index, diagnostic):
        return Impact(revision, "stale_source", changed, (), (), (), ())
    if diagnostic.artifact_state == "withdrawn":
        return Impact(revision, "withdrawn", changed, (), (), (), ())
    reverse = defaultdict(list)
    for edge in index.graph():
        if edge.relationship in _DEPENDENCY_EDGES and edge.source.path and edge.target.path:
            reverse[edge.target.path].append(edge)
    visited = set(changed)
    pending = deque(changed)
    edges = []
    truncated = False
    while pending and not truncated:
        for edge in reverse[pending.popleft()]:
            if len(edges) == _MAX_PATHS * 2 or (len(visited) == _MAX_PATHS and edge.source.path not in visited):
                truncated = True
                break
            edges.append(edge)
            if edge.source.path not in visited:
                visited.add(edge.source.path)
                pending.append(edge.source.path)
    selected = set().union(*(_check_for(path) for path in visited))
    selected.update(check for item in diagnostic.findings for check in _CAUSE_CHECKS[item.cause])
    unresolved = any(not index.find(path=path, limit=1) for path in changed)
    if unresolved or truncated or not selected:
        selected.update(("clean_build", "repository_tests"))
    if not _current(index, diagnostic):
        return Impact(revision, "stale_source", changed, (), (), (), ())
    tests = tuple(sorted(path for path in visited if path.startswith("tests/") or ".test." in path))
    return Impact(revision, "planned", changed, tuple(sorted(visited - set(changed))), tests,
                  tuple(dict.fromkeys(edges)), tuple(key for key in _CHECKS if key in selected), truncated)
