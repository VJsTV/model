"""Extract bounded, literal browser and deployment references without running source."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import re
import tomllib

_PATH = re.compile(r"[./A-Za-z0-9_-]{1,300}")
_API_PATH = re.compile(r"/api/[A-Za-z0-9_/-]{1,180}")
_CSS_TOKENS = re.compile(
    r"/\*[\s\S]*?(?:\*/|\Z)"
    r"|@import\s+(?:url\(\s*)?(['\"]?)([./\w-]+\.css)\1\s*\)?\s*;"
    r"|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"",
    re.ASCII,
)
_JSONC = re.compile(r'/\*[\s\S]*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"')
_JSONC_TOKENS = re.compile(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])')
_TOML_KEY = re.compile(r"^\s*([\w-]+)\s*=")
_SECTION = re.compile(r"^\s*\[([\w.-]+)]\s*(?:#.*)?$")
_JS_REQUEST = re.compile(r"""(fetch|request)\(\s*(['"])(/api/[A-Za-z0-9_/-]{1,180})\2\s*\)""")


def blank(value):
    return re.sub(r"[^\n]", " ", value)


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.refs = []
        self.inline = False
        self.actions = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        attribute, relationship = {
            "script": ("src", "page_script"),
            "link": ("href", "page_stylesheet"),
            "form": ("action", "page_request"),
        }.get(tag, (None, None))
        if tag == "script":
            self.inline = "src" not in attrs and attrs.get("type") in (None, "", "module", "text/javascript")
        if tag == "link" and "stylesheet" not in (attrs.get("rel") or "").lower().split():
            return
        target = attrs.get(attribute)
        if not target:
            return
        line, _ = self.getpos()
        if tag == "form":
            method = (attrs.get("method") or "GET").upper()
            if method in {"GET", "POST"} and _API_PATH.fullmatch(target):
                self.refs.append(("page_request", target, line, method))
        elif _PATH.fullmatch(target) and not target.startswith("//"):
            self.refs.append((relationship, target, line, ""))

    def handle_endtag(self, tag):
        if tag == "script":
            self.inline = False

    def handle_data(self, text):
        if self.inline:
            self.actions.append((self.getpos()[0], text))


def page_references(text, mask_javascript):
    parser = _Page()
    try:
        parser.feed(text)
        parser.close()
    except (ValueError, RecursionError):
        return ()
    for first, script in parser.actions:
        masked = mask_javascript(script)
        # Match across whitespace, but require the callee outside comments and string literals.
        for match in _JS_REQUEST.finditer(script):
            start = match.start()
            if masked[start:start + len(match[1])] == match[1] and (start == 0 or script[start - 1] not in ".$_"):
                if start and script[start - 1].isalnum():
                    continue
                parser.refs.append(("page_request", match[3], first + script.count("\n", 0, start), "GET"))
    return tuple(parser.refs)


def stylesheet_references(text):
    line = 1
    end = 0
    for match in _CSS_TOKENS.finditer(text):
        line += text.count("\n", end, match.start())
        if match[2]:
            yield "stylesheet_import", match[2], line, ""
        line += match[0].count("\n")
        end = match.end()


def jsonc(text):
    clean = _JSONC.sub(lambda match: blank(match[0]) if match[0].startswith("/") else match[0], text)
    return _JSONC_TOKENS.sub(lambda match: blank(match[0]) if match[0].startswith(",") else match[0], clean)


def config_references(language, text):
    try:
        config = tomllib.loads(text) if language == "toml" else json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return ()
    if not isinstance(config, dict):
        return ()
    if language == "toml":
        return _toml_fields(config, text)
    return _json_fields(config, text)


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate configuration key")
    return values


def _toml_fields(config, text):
    refs = []
    section = ""
    for line, raw in enumerate(text.split("\n"), 1):
        if heading := _SECTION.fullmatch(raw):
            section = heading[1]
        elif raw.lstrip().startswith("["):
            section = "unsupported"
        elif match := _TOML_KEY.match(raw):
            name = match[1]
            parent = config if not section else config.get(section)
            if isinstance(parent, dict) and (ref := _config_field(section, name, parent.get(name), line)):
                refs.append(ref)
    return tuple(refs)


def _json_fields(config, text):
    refs = []
    choices = [((), key, config.get(key)) for key in ("main", "pages_build_output_dir", "entrypoint")]
    if isinstance(config.get("assets"), dict):
        choices.append((("assets",), "directory", config["assets"].get("directory")))
    for section, key, value in choices:
        if not isinstance(value, str) or not _PATH.fullmatch(value):
            continue
        # A unique property spelling in the file gives an unambiguous source anchor.
        matches = list(re.finditer(rf'"{key}"\s*:\s*{re.escape(json.dumps(value))}', text))
        if len(matches) == 1:
            line = text.count("\n", 0, matches[0].start()) + 1
            if ref := _config_field(".".join(section), key, value, line):
                refs.append(ref)
    return tuple(refs)


def _config_field(section, key, value, line):
    if not isinstance(value, str):
        return None
    if not section and key == "run":
        if command := re.fullmatch(r"(?:node|ruby|python3?) ([./\w-]+\.(?:js|mjs|rb|py))", value):
            return "runtime_entry", command[1], line, ""
    if not _PATH.fullmatch(value):
        return None
    if not section and key in {"main", "entrypoint"}:
        return "runtime_entry", value, line, ""
    if (section, key) in {("", "pages_build_output_dir"), ("assets", "directory")}:
        return "static_output", value, line, ""
    return None
