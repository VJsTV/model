"""Bound and classify CI logs while retaining only admitted references and fixed labels."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256
import re

from ..contracts import opaque_id, require_version
from ..repo.snapshot import DIGEST, REPOSITORY, REVISION, require_match, source_language

MAX_LOG_BYTES = 256 * 1024
MAX_LINE = 4096
MAX_FINDINGS = 24
_EVENTS = {"push", "pull_request", "workflow_dispatch", "schedule", "local_fixture"}
_CONCLUSIONS = {"success", "failure", "cancelled", "skipped", "timed_out", "unknown"}
_CHECKS = {"clean_build", "repository_tests", "dependency_review", "browser_focus", "api_fixture", "deployment"}
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\n]*(?:\x07|$)")
_SECRET = re.compile(
    r"(?i)\b(?:authorization\s*[:=]|(?:[\w-]*(?:secret|token|key|password))\s*[:=])[^\n]*"
    r"|\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b"
    r"|(?:https?://|/home/|/Users/|/workspace/|/tmp/)[^\s]+"
)
_ANNOTATION = re.compile(r"::error\s+file=(?P<path>[A-Za-z0-9._/-]+),line=(?P<line>[1-9][0-9]{0,8})(?:,[^:]{0,128})?::")
_PYTHON = re.compile(r'\bFile "(?P<path>[A-Za-z0-9._/-]+)", line (?P<line>[1-9][0-9]{0,8})(?:,|$)')
_TEST = re.compile(r"\bFAILED\s+(?P<path>[A-Za-z0-9_./-]+)::(?P<test>[A-Za-z0-9_]{1,96})(?:\s|$)")
_MAX_LOCATIONS = 4


@dataclass(frozen=True, slots=True)
class Run:
    repository: str
    revision: str
    event: str
    run_id: str
    workflow: str
    job: str
    check: str
    conclusion: str
    exit_code: int | None
    log_digest: str | None
    expires_at: datetime | None

    def __post_init__(self):
        require_match(REPOSITORY, self.repository, "invalid CI repository")
        require_match(REVISION, self.revision, "full CI source revision required")
        for value in (self.run_id, self.workflow, self.job):
            opaque_id(value, "CI identifier")
        if self.event not in _EVENTS or self.check not in _CHECKS or self.conclusion not in _CONCLUSIONS:
            raise ValueError("unsupported CI metadata")
        if self.exit_code is not None and (type(self.exit_code) is not int or not 0 <= self.exit_code <= 255):
            raise ValueError("invalid CI exit status")
        if self.log_digest is None:
            if self.expires_at is not None:
                raise ValueError("CI expiry requires a pinned artifact")
        else:
            require_match(DIGEST, self.log_digest, "invalid CI artifact digest")
            _clock(self.expires_at)

    @classmethod
    def parse(cls, raw: Mapping) -> Run:
        fields = set(cls.__dataclass_fields__)
        if not isinstance(raw, Mapping) or raw.keys() != fields | {"schema_version"}:
            raise ValueError("invalid CI run manifest fields")
        require_version(raw["schema_version"])
        values = {key: raw[key] for key in fields}
        if values["expires_at"] is not None:
            if not isinstance(values["expires_at"], str):
                raise ValueError("invalid CI expiry")
            values["expires_at"] = datetime.fromisoformat(values["expires_at"])
        return cls(**values)

    def to_wire(self) -> dict:
        return {"schema_version": "1", **asdict(self),
                "expires_at": self.expires_at.isoformat() if self.expires_at else None}


def _clock(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("CI artifacts require a timezone-aware clock")


@dataclass(frozen=True, slots=True)
class Location:
    path: str
    first_line: int | None = None
    test_symbol: str | None = None


@dataclass(frozen=True, slots=True)
class Finding:
    subsystem: str
    cause: str
    confidence: str
    summary: str
    log_line: int | None
    locations: tuple[Location, ...] = ()


@dataclass(frozen=True, slots=True)
class Diagnostic:
    run: Run
    artifact_state: str
    findings: tuple[Finding, ...]

    def to_wire(self) -> dict:
        return {"schema_version": "1", "run": self.run.to_wire(), "artifact_state": self.artifact_state,
                "findings": [{**asdict(item), "locations": [asdict(location) for location in item.locations]}
                             for item in self.findings], "deployment": "unobserved", "playback": "unobserved"}


_RULES = tuple((re.compile(pattern, re.IGNORECASE), subsystem, cause, summary) for pattern, subsystem, cause, summary in (
    (r"liquid (?:syntax error|exception)|Liquid::(?:SyntaxError|Error)", "build", "liquid_render_error",
     "A Liquid render or syntax diagnostic was recorded."),
    (r"cannot find (?:module|package)|could not find gem|ModuleNotFoundError|ERR_MODULE_NOT_FOUND|npm ERR!.*(?:lockfile|lock file)",
     "dependencies", "dependency_resolution", "Dependency resolution or lock verification failed."),
    (r"stale generated (?:output|artifact)|(?:_site|generated output).*(?:out of date|must be rebuilt)",
     "build", "stale_generated_output", "Generated output appears stale. Reproduce from a clean build."),
    (r"(?:focus order|focus must|keyboard focus|focus regression).*(?:fail|mismatch|expected)|(?:fail|mismatch).*keyboard focus",
     "browser", "focus_regression", "A keyboard focus assertion was reported."),
    (r"API (?:fixture|assertion).*(?:mismatch|failed|expected)|HTTP status mismatch",
     "api", "api_fixture_assertion", "An API fixture assertion was reported."),
    (r"\bAssertionError\b|\bassertion failed\b|\bFAILED\s+[A-Za-z0-9_./-]+::",
     "tests", "test_assertion", "A test assertion was reported."),
))


def _location(path, line, symbol, paths, tests):
    if path not in paths:
        return None
    if symbol is not None and symbol not in tests.get(path, ()):
        return None
    return Location(path, int(line) if line else None, symbol)


def _findings(payload: bytes, paths: frozenset[str], tests: Mapping[str, frozenset[str]]) -> tuple[Finding, ...]:
    findings = []
    locations = []
    hits = set()
    for number, line in enumerate(payload.decode("utf-8", errors="strict").splitlines(), 1):
        if len(line) > MAX_LINE:
            continue
        line = _SECRET.sub("[redacted]", _ANSI.sub("", line))
        if any(ord(char) < 32 and char != "\t" for char in line):
            continue
        if match := _ANNOTATION.search(line) or _PYTHON.search(line):
            place = _location(match["path"], match["line"], None, paths, tests)
            if place is not None:
                locations.append((number, place))
        if match := _TEST.search(line):
            place = _location(match["path"], None, match["test"], paths, tests)
            if place is not None:
                locations.append((number, place))
        locations = [(line_no, place) for line_no, place in locations[-_MAX_LOCATIONS:]
                     if number - line_no <= 8]
        for pattern, subsystem, cause, summary in _RULES:
            if pattern.search(line):
                key = (cause, tuple(dict.fromkeys(place for _, place in locations)))
                if key not in hits:
                    hits.add(key)
                    findings.append(Finding(subsystem, cause, "likely", summary, number, key[1]))
                break
        if len(findings) == MAX_FINDINGS:
            break
    return tuple(findings)


def diagnose(run: Run, *, now: datetime, admitted: Callable[[Run], bool], read_log: Callable[[], bytes | None],
             source_paths: frozenset[str] = frozenset(), tests: Mapping[str, frozenset[str]] | None = None) -> Diagnostic:
    """Authorize before reading. The producer owns the CI conclusion and artifact hash."""
    _clock(now)
    tests = tests if tests is not None else {}
    for path in source_paths:
        source_language(path)
    if admitted(run) is not True:
        return Diagnostic(run, "withdrawn", ())
    if run.log_digest is None:
        return Diagnostic(run, "missing", ())
    if now >= run.expires_at:
        return Diagnostic(run, "expired", ())
    try:
        payload = read_log()
    except OSError:
        return Diagnostic(run, "missing", ())
    if payload is None:
        return Diagnostic(run, "missing", ())
    if type(payload) is not bytes or not 0 < len(payload) <= MAX_LOG_BYTES:
        return Diagnostic(run, "invalid", ())
    if sha256(payload).hexdigest() != run.log_digest:
        return Diagnostic(run, "digest_mismatch", ())
    if run.conclusion == "success" and run.exit_code not in (0, None):
        return Diagnostic(run, "inconsistent", ())
    try:
        findings = _findings(payload, source_paths, tests) if run.conclusion == "failure" else ()
    except UnicodeError:
        return Diagnostic(run, "invalid", ())
    if admitted(run) is not True:
        return Diagnostic(run, "withdrawn", ())
    if run.conclusion == "failure" and not findings:
        findings = (Finding("unknown", "unclassified_failure", "uncertain", "The recorded failure needs review.", None),)
    return Diagnostic(run, "verified_digest", findings)
