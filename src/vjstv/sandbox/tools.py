"""Typed, default-deny inspection and patch proposals for admitted snapshots."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from difflib import unified_diff
from enum import StrEnum
from hashlib import sha256
from io import StringIO
from threading import Event, Lock
from typing import ClassVar

from vjstv.contracts import ContractError, opaque_id

from .runner import FixtureRunner
from .snapshot import SourceSnapshot, require_path, require_sha256, source_text

MAX_PATCH_BYTES = 128 * 1024


class Tool(StrEnum):
    LIST = "list_sources"
    READ = "read_source"
    SEARCH = "search_sources"
    PROPOSE = "propose_patch"
    RUN_FIXTURE = "run_fixture"


class ToolDenied(PermissionError):
    """A tool request exceeded its approved authority."""


@dataclass(frozen=True, slots=True)
class ListSources:
    tool: ClassVar[Tool] = Tool.LIST


@dataclass(frozen=True, slots=True)
class ReadSource:
    tool: ClassVar[Tool] = Tool.READ
    path: str
    first_line: int = 1
    last_line: int = 100

    def __post_init__(self) -> None:
        require_path(self.path)
        if (type(self.first_line) is not int or type(self.last_line) is not int
                or not 1 <= self.first_line <= self.last_line <= 65_536 or self.last_line - self.first_line >= 200):
            raise ContractError("invalid source line range")


@dataclass(frozen=True, slots=True)
class SearchSources:
    tool: ClassVar[Tool] = Tool.SEARCH
    query: str
    limit: int = 10

    def __post_init__(self) -> None:
        if (not isinstance(self.query, str) or not self.query.isprintable() or not self.query.strip()
                or len(self.query) > 160 or type(self.limit) is not int or not 1 <= self.limit <= 20):
            raise ContractError("invalid literal source search")


@dataclass(frozen=True, slots=True)
class Edit:
    path: str
    expected_sha256: str
    replacement: str = field(repr=False)

    def __post_init__(self) -> None:
        require_path(self.path)
        require_sha256(self.expected_sha256)
        if not isinstance(self.replacement, str) or len(self.replacement) > 24 * 1024:
            raise ContractError("invalid patch replacement")
        try:
            source_text(self.replacement.encode(), limit=24 * 1024)
        except UnicodeError:
            raise ContractError("patch replacement must be UTF-8") from None


@dataclass(frozen=True, slots=True)
class ProposePatch:
    tool: ClassVar[Tool] = Tool.PROPOSE
    edits: tuple[Edit, ...]

    def __post_init__(self) -> None:
        if (not isinstance(self.edits, tuple) or not 1 <= len(self.edits) <= 8
                or not all(isinstance(item, Edit) for item in self.edits)
                or len({item.path for item in self.edits}) != len(self.edits)):
            raise ContractError("invalid patch edit set")


@dataclass(frozen=True, slots=True)
class RunFixture:
    tool: ClassVar[Tool] = Tool.RUN_FIXTURE
    fixture_id: str
    proposal_id: str | None = None

    def __post_init__(self) -> None:
        opaque_id(self.fixture_id, "fixture ID")
        if self.proposal_id is not None:
            require_sha256(self.proposal_id)


ToolRequest = ListSources | ReadSource | SearchSources | ProposePatch | RunFixture
_REQUEST_TYPES = {cls.tool: cls for cls in (ListSources, ReadSource, SearchSources, ProposePatch, RunFixture)}


def parse_tool_request(raw: Mapping) -> ToolRequest:
    if not isinstance(raw, Mapping) or raw.get("schema_version") != "1":
        raise ContractError("invalid tool request version")
    try:
        tool = Tool(raw.get("tool"))
    except ValueError:
        raise ToolDenied("tool is not registered") from None
    fields = {key: value for key, value in raw.items() if key not in {"schema_version", "tool"}}
    try:
        if tool is Tool.PROPOSE:
            edits = fields.get("edits")
            if not isinstance(edits, list) or not 1 <= len(edits) <= 8:
                raise ContractError("invalid patch edit set")
            fields["edits"] = tuple(Edit(**item) for item in edits)
        return _REQUEST_TYPES[tool](**fields)
    except (TypeError, ValueError):
        raise ContractError("invalid tool arguments") from None


@dataclass(frozen=True, slots=True)
class PatchProposal:
    source_sha: str
    snapshot_sha256: str
    patch_sha256: str
    proposal_id: str
    edits: tuple[Edit, ...] = field(repr=False)
    diff: str = field(repr=False)

    def to_wire(self) -> dict:
        return {"schema_version": "1", "source_sha": self.source_sha, "snapshot_sha256": self.snapshot_sha256,
                "patch_sha256": self.patch_sha256, "proposal_id": self.proposal_id,
                "changed_paths": [item.path for item in self.edits], "diff": self.diff}


class RepositoryBroker:
    def __init__(self, snapshot: SourceSnapshot, *, capabilities: frozenset[Tool] = frozenset(),
                 editable_paths: frozenset[str] = frozenset(), fixtures: FixtureRunner | None = None):
        if (not isinstance(snapshot, SourceSnapshot) or not isinstance(capabilities, frozenset)
                or not all(isinstance(tool, Tool) for tool in capabilities)
                or not isinstance(editable_paths, frozenset)
                or not editable_paths <= {item.path for item in snapshot.files}
                or (fixtures is not None and not isinstance(fixtures, FixtureRunner))):
            raise ContractError("invalid broker scope")
        self._snapshot = snapshot
        self._capabilities = capabilities
        self._editable = editable_paths
        self._fixtures = fixtures
        self._proposals: dict[str, PatchProposal] = {}
        self._proposal_lock = Lock()

    def _require(self, request: ToolRequest) -> None:
        tool = getattr(type(request), "tool", None)
        if _REQUEST_TYPES.get(tool) is not type(request) or tool not in self._capabilities:
            raise ToolDenied("tool is outside the approved capability set")

    def dispatch(self, request: ToolRequest, *, cancel: Event | None = None) -> dict:
        self._require(request)
        envelope = {"schema_version": "1", "source_sha": self._snapshot.source_sha,
                    "snapshot_sha256": self._snapshot.sha256}
        if isinstance(request, ListSources):
            return {**envelope, "files": [{"path": item.path, "sha256": item.sha256} for item in self._snapshot.files]}
        if isinstance(request, ReadSource):
            item = self._snapshot.file(request.path)
            if item is None:
                raise ToolDenied("source is outside the approved snapshot")
            lines = StringIO(item.data.decode(), newline="\n").readlines()
            if request.first_line > len(lines):
                raise ContractError("source line range does not exist")
            last = min(len(lines), request.last_line)
            text = "".join(lines[request.first_line - 1:last])
            if len(text.encode()) > 16 * 1024:
                raise ContractError("source excerpt exceeds output limit")
            return {**envelope, "path": item.path, "file_sha256": item.sha256,
                    "first_line": request.first_line, "last_line": last, "text": text}
        if isinstance(request, SearchSources):
            return {**envelope, "matches": self._search(request)}
        if isinstance(request, RunFixture):
            return {**envelope, **self._run_fixture(request, cancel)}
        return self._propose(request).to_wire()

    def _run_fixture(self, request: RunFixture, cancel: Event | None) -> dict:
        runner = self._fixtures
        if runner is None:
            raise ToolDenied("fixture execution is unavailable")
        plan = runner.plan(request.fixture_id)
        if plan is None or (item := self._snapshot.file(plan.path)) is None:
            raise ToolDenied("fixture is outside the approved test registry or snapshot")
        proposal = None
        source = item.data
        if request.proposal_id is not None:
            with self._proposal_lock:
                proposal = self._proposals.get(request.proposal_id)
            if proposal is None or len(proposal.edits) != 1 or proposal.edits[0].path != plan.path:
                raise ToolDenied("proposal is unknown or changes files outside the fixture")
            source = proposal.edits[0].replacement.encode()
        return {
            "proposal_id": proposal.proposal_id if proposal else None,
            "patch_sha256": proposal.patch_sha256 if proposal else None,
            "changed_paths": [edit.path for edit in proposal.edits] if proposal else [],
            "tested_sha256": sha256(source).hexdigest(),
            **runner.execute(plan, source, cancel),
        }

    def _search(self, request: SearchSources) -> list[dict]:
        matches = []
        for item in self._snapshot.files:
            for number, raw_line in enumerate(StringIO(item.data.decode(), newline="\n"), start=1):
                line = raw_line.removesuffix("\n").removesuffix("\r")
                index = line.find(request.query)
                if index >= 0:
                    start = max(0, index - 48)
                    matches.append({"path": item.path, "line": number, "column": index + 1,
                                    "file_sha256": item.sha256, "excerpt": line[start:start + 256]})
                    if len(matches) == request.limit:
                        return matches
        return matches

    def _propose(self, request: ProposePatch) -> PatchProposal:
        edits = tuple(sorted(request.edits, key=lambda item: item.path))
        chunks = []
        for edit in edits:
            if edit.path not in self._editable:
                raise ToolDenied("path is outside the approved patch scope")
            item = self._snapshot.file(edit.path)
            if item.sha256 != edit.expected_sha256:
                raise ToolDenied("patch base digest is stale")
            original = item.data.decode()
            if original == edit.replacement:
                raise ContractError("patch edit is unchanged")
            lines = unified_diff(StringIO(original, newline="\n").readlines(),
                                 StringIO(edit.replacement, newline="\n").readlines(),
                                 fromfile=f"a/{item.path}", tofile=f"b/{item.path}")
            chunks.extend(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n" for line in lines)
        diff = "".join(chunks)
        if len(diff.encode()) > MAX_PATCH_BYTES:
            raise ContractError("patch preview exceeds output limit")
        patch_sha = sha256(diff.encode()).hexdigest()
        proposal_id = sha256(f"{self._snapshot.sha256}:{patch_sha}".encode()).hexdigest()
        proposal = PatchProposal(self._snapshot.source_sha, self._snapshot.sha256, patch_sha, proposal_id, edits, diff)
        with self._proposal_lock:
            if proposal_id not in self._proposals and len(self._proposals) >= 16:
                raise ToolDenied("proposal capacity reached")
            self._proposals[proposal_id] = proposal
        return proposal
