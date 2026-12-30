"""Resolve literal source references into a graph over admitted snapshot files."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import posixpath
import re
from typing import TYPE_CHECKING

from .source import Reference

if TYPE_CHECKING:
    from . import SourceCitation


@dataclass(frozen=True, order=True, slots=True)
class Node:
    kind: str
    path: str
    symbol: str = ""


@dataclass(frozen=True, slots=True)
class Edge:
    source: Node
    relationship: str
    target: Node
    citation: SourceCitation


def _owner_pattern(pattern: str) -> re.Pattern:
    prefix = "" if pattern.startswith("/") or "/" in pattern.rstrip("/") else r"(?:.*/)?"
    suffix = ".+" if pattern.endswith("/") else r"(?:/.*)?"
    escaped = re.escape(pattern.lstrip("/"))
    escaped = escaped.replace(r"\*\*/", "(?:.*/)?").replace(r"\*\*", ".*")
    return re.compile(prefix + escaped.replace(r"\*", "[^/]*").replace(r"\?", "[^/]") + suffix)


def _relative(path: str, target: str) -> str:
    return posixpath.normpath(posixpath.join(posixpath.dirname(path), target))


def _test_path(path: str) -> bool:
    return any(part in {"tests", "test", "spec", "__tests__"} for part in path.split("/")[:-1]) or bool(
        re.search(r"(?:^|/)(?:test_.*|.*\.(?:test|spec))\.[^/]+$", path))


def build_graph(files: dict[str, tuple[str, tuple[Reference, ...]]],
                citations: list[SourceCitation]) -> tuple[Edge, ...]:
    anchors = {(item.path, item.first_line): item for item in citations if item.kind == "reference"}
    symbols = {(item.path, item.symbol) for item in citations if item.kind == "symbol"}
    routes = defaultdict(set)
    route_declarations = defaultdict(list)
    collections = defaultdict(list)
    owners_file = next((path for path in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
                        if path in files), None)
    owners = [(_owner_pattern(ref.subject), ref) for ref in files[owners_file][1]] if owners_file else []
    for path, (language, refs) in files.items():
        for ref in refs:
            if (ref.kind in {"route", "file_route"} and not _test_path(path)
                    and (path, ref.line) in anchors):
                declaration = ref.subject
                if ref.kind == "file_route":
                    matched = re.fullmatch(r"functions(/api/[A-Za-z0-9_/-]+)\.(?:js|mjs)", path)
                    if not matched:
                        continue
                    route_path = matched[1].removesuffix("/index")
                    declaration = f"{ref.subject} {route_path}"
                route = Node("route", path, declaration)
                routes[declaration.split(" ", 1)[1]].add(route)
                route_declarations[path].append((route, ref))
            if ref.kind == "collection_declaration" and language == "yaml" and path in {"_config.yml", "_config.yaml"}:
                collections[ref.target].append(Node("collection", path, ref.target))

    edges: set[Edge] = set()

    def add(source: Node, kind: str, target: Node, path: str, line: int) -> None:
        if citation := anchors.get((path, line)):
            edges.add(Edge(source, kind, target, citation))

    def module(path: str, name: str) -> str | None:
        if not name.startswith(("./", "../")):
            return None
        base = _relative(path, name)
        candidates = [base, *(base + suffix for suffix in (".js", ".mjs", ".cjs")), base + "/index.js"]
        return next((candidate for candidate in candidates if candidate in files), None)

    def binding(path: str, name: str, bindings: dict[str, str]) -> Node | None:
        if (path, name) in symbols:
            return Node("symbol", path, name)
        if name in bindings:
            relative, original = bindings[name].split("#", 1)
            if target := module(path, relative):
                if (target, original) in symbols:
                    return Node("symbol", target, original)
        return None

    for path, (_, refs) in files.items():
        file = Node("file", path)
        for pattern, rule in reversed(owners):
            if pattern.fullmatch(path):
                for owner in rule.target.split():
                    add(file, "owned_by", Node("owner", "", owner), owners_file, rule.line)
                break
        bindings = {ref.subject: ref.target for ref in refs if ref.kind == "js_binding"}
        for route, declaration in route_declarations[path]:
            if handler := binding(path, declaration.target, bindings):
                add(route, "handled_by", handler, path, declaration.line)
        for ref in refs:
            if ref.kind == "js_import" and (target := module(path, ref.target)):
                add(file, "imports", Node("file", target), path, ref.line)
                if _test_path(path) and (target, ref.subject) in symbols:
                    add(file, "test_imports", Node("symbol", target, ref.subject), path, ref.line)
            elif ref.kind == "relative" and (target := _relative(path, ref.target)) in files:
                add(file, "imports", Node("file", target), path, ref.line)
            elif ref.kind == "python_module":
                name = ref.target.lstrip(".")
                level = len(ref.target) - len(name)
                base = path.split("/")[:-level] if level else []
                if level <= path.count("/"):
                    prefix = "/".join([*base, *name.split(".")]).rstrip("/")
                    for target in (prefix + ".py", prefix + "/__init__.py"):
                        if target in files:
                            add(file, "imports", Node("file", target), path, ref.line)
            elif ref.kind == "guard":
                relative, name = ref.target.split("#", 1)
                if (target := module(path, relative)) and (target, name) in symbols and (path, ref.subject) in symbols:
                    add(Node("symbol", path, ref.subject), "calls_guard", Node("symbol", target, name), path, ref.line)
            elif ref.kind == "test_request" and _test_path(path):
                matches = routes.get(ref.target, ())
                # A literal request without options supplies only a route path. Ambiguous methods abstain.
                if len(matches) == 1:
                    add(file, "test_requests", next(iter(matches)), path, ref.line)
            elif ref.kind in {"include", "render", "layout"}:
                directory = "_layouts" if ref.kind == "layout" else "_includes"
                base = f"{directory}/{ref.target}"
                for target in (base, base + ".html", base + ".liquid"):
                    if target in files:
                        add(file, "uses_" + ref.kind, Node("file", target), path, ref.line)
                        break
            elif ref.kind == "collection":
                for target in collections.get(ref.target, ()):
                    add(file, "reads_collection", target, path, ref.line)
        for slug, declarations in collections.items():
            if path.startswith(f"_{slug}/"):
                for collection in declarations:
                    config_refs = files[collection.path][1]
                    for ref in config_refs:
                        if ref.kind == "collection_declaration" and ref.target == slug:
                            add(collection, "contains_source", file, collection.path, ref.line)
    return tuple(sorted(edges, key=lambda edge: (edge.source, edge.relationship, edge.target,
                                                edge.citation.path, edge.citation.first_line)))
