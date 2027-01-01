"""Resolve literal source references into a graph over admitted snapshot files."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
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

    def to_wire(self) -> dict:
        return {"schema_version": "1", "source": asdict(self.source), "relationship": self.relationship,
                "target": asdict(self.target), "citation": self.citation.to_wire()}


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
    declarations = defaultdict(set)
    for item in citations:
        if item.kind == "symbol":
            declarations[item.path, item.symbol].add(item.first_line)
    symbols = {key for key, lines in declarations.items() if len(lines) == 1}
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
                collections[ref.target].append((Node("collection", path, ref.target), ref.line))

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

    def python_module(path: str, name: str) -> str | None:
        tail = name.lstrip(".")
        level = len(name) - len(tail)
        if level > path.count("/"):
            return None
        roots = (path.split("/")[:-level],) if level else ([], ["src"])
        bases = ("/".join([*root, *tail.split(".")]).rstrip("/") for root in roots)
        candidates = {target for base in bases for target in (base + ".py", base + "/__init__.py") if target in files}
        return next(iter(candidates)) if len(candidates) == 1 else None

    def rust_module(path: str, module_name: str) -> str | None:
        parent = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
        if path.rsplit("/", 1)[-1] not in {"main.rs", "lib.rs", "mod.rs"}:
            parent = path.removesuffix(".rs") + "/"
        base = parent + module_name
        candidates = [candidate for candidate in (base + ".rs", base + "/mod.rs") if candidate in files]
        return candidates[0] if len(candidates) == 1 else None

    def browser_path(path: str, target: str) -> str:
        return posixpath.normpath(target[1:]) if target.startswith("/") else _relative(path, target)

    def binding(path: str, name: str, bindings: dict[str, str]) -> Node | None:
        if (path, name) in symbols:
            return Node("symbol", path, name)
        if name in bindings:
            relative, original = bindings[name].split("#", 1)
            if target := module(path, relative):
                if (target, original) in symbols:
                    return Node("symbol", target, original)
        return None

    for path, (language, refs) in files.items():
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
            elif ref.kind == "python_module" and (target := python_module(path, ref.target)):
                add(file, "imports", Node("file", target), path, ref.line)
            elif ref.kind in {"python_call", "js_call", "rust_call"} and (path, ref.subject) in symbols:
                target = None
                if ref.kind == "js_call":
                    target = binding(path, ref.target, bindings)
                elif ref.kind == "python_call":
                    name, separator, symbol = ref.target.partition("#")
                    destination = python_module(path, name) if separator else path
                    if (destination, symbol or name) in symbols:
                        target = Node("symbol", destination, symbol or name)
                else:
                    qualifier, symbol = ref.target.split("::")
                    if qualifier == "crate" and path.endswith(("/lib.rs", "/main.rs")):
                        destination = path
                    else:
                        destination = (rust_module(path, qualifier) if any(
                            item.kind == "rust_module" and item.target == qualifier for item in refs) else None)
                    if (destination, symbol) in symbols:
                        target = Node("symbol", destination, symbol)
                if target:
                    add(Node("symbol", path, ref.subject), "calls", target, path, ref.line)
            elif ref.kind == "rust_module" and (target := rust_module(path, ref.target)):
                add(file, "imports", Node("file", target), path, ref.line)
            elif ref.kind == "page_request" and not _test_path(path):
                for route in sorted(routes.get(ref.target, ())):
                    if route.symbol.split(" ", 1)[0] in {ref.subject, "ANY"}:
                        add(file, "requests_api", route, path, ref.line)
            elif ref.kind in {"page_script", "page_stylesheet", "stylesheet_import", "runtime_entry"}:
                target = browser_path(path, ref.target)
                if target in files:
                    add(file, {"page_script": "loads_script", "page_stylesheet": "loads_stylesheet",
                               "stylesheet_import": "imports", "runtime_entry": "configures_entrypoint"}[ref.kind],
                        Node("file", target), path, ref.line)
            elif ref.kind == "static_output" and (language != "yaml" or path in {"_config.yml", "_config.yaml"}):
                target = browser_path(path, ref.target)
                if target not in {".", ".."} and not target.startswith(("../", "/")):
                    add(file, "configures_output", Node("build_output", target), path, ref.line)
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
                for target, _ in collections.get(ref.target, ()):
                    add(file, "reads_collection", target, path, ref.line)
        top, separator, _ = path.partition("/")
        if separator and top.startswith("_"):
            for collection, line in collections.get(top[1:], ()):
                add(collection, "contains_source", file, collection.path, line)
    return tuple(sorted(edges, key=lambda edge: (edge.source, edge.relationship, edge.target,
                                                edge.citation.path, edge.citation.first_line)))
