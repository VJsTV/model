"""Static source spans and literal references for offline repository indexing."""
from __future__ import annotations

import ast
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
import json
import re

_WHITESPACE = re.compile(r"\s*")

MAX_SPAN = 32
MAX_TEXT = 8000
_NAME = r"[A-Za-z_$][\w$]*"
_ROUTE = r"/api/[A-Za-z0-9_/-]+"
_METHOD = r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
_FILE_HANDLER = re.compile(r"onRequest(Get|Post|Put|Patch|Delete|Head|Options)?$")
_JS_IMPORT = re.compile(r"^\s*import\s+\{([^{}]+)\}\s+from\s+['\"]([^'\"]+)['\"]\s*;?\s*$")
_JS_FUNCTION = re.compile(rf"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+({_NAME})\s*\(")
_JS_VALUE = re.compile(rf"^\s*(?:export\s+)?(?:const|let|class)\s+({_NAME})\b")
_JS_ROUTE = re.compile(rf"^\s*['\"]({_ROUTE})['\"]\s*:\s*\{{\s*({_METHOD})\s*:\s*({_NAME})\s*\}},?\s*$")
_JS_TEST = re.compile(rf"\b(?:fetch|request)\(\s*['\"]({_ROUTE})['\"]\s*(?:\)|,)")
_JS_NO_LITERALS = re.compile(r"/\*[\s\S]*?(?:\*/|\Z)|//[^\n]*|'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`")
_RUBY_DEF = re.compile(r"^\s*(class|module|def)\s+(\w+(?:(?:::|\.)\w+)*[?!]?)")
_RUBY_REQUIRE = re.compile(r"^\s*require_relative\s*['\"]([A-Za-z0-9_./-]+)['\"]\s*(?:#.*)?$")
_LIQUID_TAG = re.compile(r"{%-?\s*(include|render|layout)\s+['\"]?([\w./-]+)['\"]?(?:\s+[^%]*?)?\s*-?%}")
_LIQUID_FOR = re.compile(r"{%-?\s*for\s+\w+\s+in\s+site\.([a-zA-Z_]\w*)\s*-?%}")
_LIQUID_BLOCK = re.compile(r"{%-?\s*(?:comment|raw)\s*-?%}[\s\S]*?(?:{%-?\s*end(?:comment|raw)\s*-?%}|\Z)")
_YAML_KEY = re.compile(r"( *)([A-Za-z_][\w.-]*):(?:[ \t]+(.*))?")
_OWNER = re.compile(r"(?P<pattern>/?[A-Za-z0-9_.*?/-]+)\s+(?P<owners>@[\w/-]+(?:\s+@[\w/-]+)*)")


@dataclass(frozen=True, slots=True)
class Span:
    kind: str
    symbol: str
    first: int
    last: int


@dataclass(frozen=True, slots=True)
class Reference:
    kind: str
    target: str
    line: int
    subject: str = ""


def _python(text: str) -> tuple[list[Span], list[Reference]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return [], []
    spans: list[Span] = []
    references: list[Reference] = []

    def walk(node: ast.AST, prefix: str = "") -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix += node.name
            spans.append(Span("symbol", prefix, node.lineno, node.end_lineno or node.lineno))
            prefix += "."
        if isinstance(node, ast.Import):
            references.extend(Reference("python_module", item.name, node.lineno) for item in node.names)
        if isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            references.append(Reference("python_module", module, node.lineno))
            if node.module is None:
                references.extend(Reference("python_module", module + item.name, node.lineno)
                                  for item in node.names if item.name != "*")
        for child in ast.iter_child_nodes(node):
            walk(child, prefix)

    try:
        walk(tree)
    except RecursionError:
        return [], []
    return spans, references


def _blank(match: re.Match) -> str:
    return re.sub(r"[^\n]", " ", match[0])


def _javascript(text: str) -> tuple[list[Span], list[Reference]]:
    # Match structure against masked strings and comments so examples inside them cannot define symbols.
    raw_lines = text.split("\n")
    masked = _JS_NO_LITERALS.sub(_blank, text).split("\n")
    spans: list[Span] = []
    references: list[Reference] = []
    imports: dict[str, tuple[str, str]] = {}
    functions: list[tuple[str, int, int]] = []
    for number, (raw, line) in enumerate(zip(raw_lines, masked), 1):
        if declaration := _JS_FUNCTION.match(line):
            name = declaration[1]
            last = _function_end(masked, number)
            spans.append(Span("symbol", name, number, last))
            functions.append((name, number, last))
            if line.lstrip().startswith("export ") and (match := _FILE_HANDLER.fullmatch(name)):
                references.append(Reference("file_route", name, number, (match[1] or "ANY").upper()))
        elif declaration := _JS_VALUE.match(line):
            spans.append(Span("symbol", declaration[1], number, number))
        if line.lstrip().startswith("import ") and (match := _JS_IMPORT.fullmatch(raw)):
            for binding in match[1].split(","):
                parts = binding.strip().split()
                if len(parts) == 1 or (len(parts) == 3 and parts[1] == "as"):
                    imports[parts[-1]] = (match[2], parts[0])
                    references.append(Reference("js_import", match[2], number, parts[0]))
        if (match := _JS_ROUTE.fullmatch(raw)) and re.search(rf"\b{match[2]}\s*:\s*{re.escape(match[3])}(?![\w$])", line):
            spans.append(Span("route", f"{match[2]} {match[1]}", number, number))
            references.append(Reference("route", match[3], number, f"{match[2]} {match[1]}"))
        for match in _JS_TEST.finditer(raw):
            if re.match(r"(?:fetch|request)\(", line[match.start():]):
                references.append(Reference("test_request", match[1], number))
    for name, first, last in functions:
        for number in range(first, last + 1):
            for call in re.finditer(rf"(?<![.\w$])({_NAME})\s*\(", masked[number - 1]):
                local = call[1]
                if local in imports and imports[local][1].lower().startswith(("guard", "require")):
                    module, original = imports[local]
                    references.append(Reference("guard", f"{module}#{original}", number, name))
    for local, (module, original) in imports.items():
        references.append(Reference("js_binding", f"{module}#{original}", 1, local))
    return spans, references


def _function_end(lines: list[str], first: int) -> int:
    depth = 0
    opened = False
    for number in range(first, min(first + 256, len(lines) + 1)):
        line = lines[number - 1]
        if number == first:
            # Begin at a simple parameter list followed by the body opener.
            suffix = re.search(r"\)\s*\{", line)
            if suffix is None:
                return first
            line = line[suffix.end() - 1:]
        opened = opened or "{" in line
        depth += line.count("{") - line.count("}")
        if opened and depth == 0:
            return number
    return first


def _yaml(lines: list[str]) -> tuple[list[Span], list[Reference]]:
    # A conservative block-mapping subset. Unsupported YAML remains searchable text.
    spans: list[Span] = []
    references: list[Reference] = []
    parents: list[tuple[int, str, bool]] = []
    keys: set[tuple[str, ...]] = set()
    child_depths: dict[tuple[str, ...], int] = {}
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key = _YAML_KEY.fullmatch(line)
        if not key or (key[3] and key[3][0] in "[{}]|>&*!\"'"):
            return [], []
        depth, name, value = len(key[1]), key[2], key[3]
        while parents and depth <= parents[-1][0]:
            parents.pop()
        if (not parents and depth) or (parents and not parents[-1][2]):
            return [], []
        parent_path = tuple(parent[1] for parent in parents)
        path = (*parent_path, name)
        if path in keys or child_depths.setdefault(parent_path, depth) != depth:
            return [], []
        keys.add(path)
        parents.append((depth, name, not value or value.startswith("#")))
        spans.append(Span("key", ".".join(path), number, number))
        if len(path) == 2 and path[0] == "collections":
            references.append(Reference("collection_declaration", name, number))
        if len(path) == 1 and name == "layout" and value and re.fullmatch(r"[\w./-]+", value):
            references.append(Reference("layout", value, number))
    return spans, references


def _json_spans(text: str) -> list[Span]:
    def unique(pairs):
        result = dict(pairs)
        if len(pairs) != len(result):
            raise ValueError("duplicate JSON key")
        return result

    def invalid_constant(value):
        raise ValueError(f"invalid JSON constant {value}")

    decoder = json.JSONDecoder(object_pairs_hook=unique, parse_constant=invalid_constant)
    spans: list[Span] = []
    try:
        if not isinstance(decoder.decode(text.strip()), dict):
            return []
        line_ends = [match.start() for match in re.finditer("\n", text)]
        first = _WHITESPACE.match(text, text.index("{") + 1).end()
        while first < len(text) and text[first] == '"':
            key, colon = decoder.raw_decode(text, first)
            value = text.index(":", colon) + 1
            value = _WHITESPACE.match(text, value).end()
            _, last = decoder.raw_decode(text, value)
            if len(key) <= 160 and key.isprintable():
                spans.append(Span("key", key, bisect_right(line_ends, first) + 1,
                                  bisect_right(line_ends, last - 1) + 1))
            comma = _WHITESPACE.match(text, last).end()
            first = _WHITESPACE.match(text, comma + 1).end()
    except (ValueError, RecursionError):
        return []
    return spans


def _liquid(text: str, lines: list[str]) -> tuple[list[Span], list[Reference]]:
    spans: list[Span] = []
    references: list[Reference] = []
    if lines[0].strip() == "---":
        end = next((index for index in range(1, len(lines)) if lines[index].strip() == "---"), None)
        if end is None:
            return [], []
        keys, config_references = _yaml(["", *lines[1:end]])
        spans = [Span("front_matter", span.symbol, span.first, span.last) for span in keys]
        references.extend(ref for ref in config_references if ref.kind == "layout")
        text = "\n" * (end + 1) + "\n".join(lines[end + 1:])
    for number, line in enumerate(_LIQUID_BLOCK.sub(_blank, text).split("\n"), 1):
        references.extend(Reference(match[1], match[2], number) for match in _LIQUID_TAG.finditer(line))
        references.extend(Reference("collection", match[1], number) for match in _LIQUID_FOR.finditer(line))
    return spans, references


def analyze(language: str, text: str) -> tuple[list[Span], list[Reference]]:
    lines = text.split("\n")
    if language == "python":
        return _python(text)
    if language == "javascript":
        return _javascript(text)
    if language == "ruby":
        return (
            [Span("symbol", match[2], number, number) for number, line in enumerate(lines, 1)
             if (match := _RUBY_DEF.match(line))],
            [Reference("relative", match[1] + ".rb" if not match[1].endswith(".rb") else match[1], number)
             for number, line in enumerate(lines, 1) if (match := _RUBY_REQUIRE.match(line))],
        )
    if language == "yaml":
        return _yaml(lines)
    if language == "json":
        return _json_spans(text), []
    if language == "liquid":
        return _liquid(text, lines)
    if language == "documentation" and lines[0].strip() == "---":
        spans, _ = _liquid(text, lines)
        return spans, []
    if language == "owners":
        return [], [Reference("ownership", match["owners"], number, match["pattern"])
                    for number, line in enumerate(lines, 1) if (match := _OWNER.fullmatch(line.strip()))]
    return [], []


def chunks(text: str, spans: list[Span], references: list[Reference]) -> Iterator[tuple[Span, str]]:
    # Keep CRLF and final newlines in the exact quoted line slices.
    lines = text.split("\n")
    lines = [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    seen: set[Span] = set()
    anchors = [Span("reference", "", line, line) for line in sorted({ref.line for ref in references})]
    fallback = list(_fallback(lines))
    for span in [*spans, *anchors, *fallback]:
        last = min(span.last, span.first + MAX_SPAN - 1, len(lines))
        parts = []
        size = 0
        for number in range(span.first, last + 1):
            line = lines[number - 1]
            if size + len(line) > MAX_TEXT:
                break
            parts.append(line)
            size += len(line)
        if parts:
            bounded = Span(span.kind, span.symbol, span.first, span.first + len(parts) - 1)
            if bounded not in seen:
                seen.add(bounded)
                yield bounded, "".join(parts)


def _fallback(lines: list[str]) -> Iterator[Span]:
    start = 1
    size = 0
    for number, line in enumerate(lines, 1):
        if number - start == MAX_SPAN or size + len(line) > MAX_TEXT:
            if number > start:
                yield Span("text", "", start, number - 1)
            start = number
            size = 0
        if len(line) > MAX_TEXT:
            start = number + 1
        else:
            size += len(line)
    if start <= len(lines):
        yield Span("text", "", start, len(lines))
