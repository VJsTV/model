"""Exact, revisioned programme windows and application deadlines."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..contracts import ContractError, EvidenceRef, require_version
from ..identity.contracts import parse_fields, wire
from ..rights import require_instant
from .contracts import Key, Kind
from .search import project_current


class WindowKind(StrEnum):
    PERFORMANCE = "performance"
    APPLICATION = "application"


class WindowState(StrEnum):
    SCHEDULED = "scheduled"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Window:
    edition: Key
    kind: WindowKind
    sequence: int
    starts_at: datetime
    ends_at: datetime
    zone: str
    state: WindowState
    evidence: EvidenceRef

    def __post_init__(self):
        if (not isinstance(self.edition, Key) or self.edition.kind is not Kind.EVENT_EDITION
                or not isinstance(self.kind, WindowKind) or not isinstance(self.state, WindowState)
                or type(self.sequence) is not int or not 1 <= self.sequence < 2**53
                or not isinstance(self.zone, str) or not 1 <= len(self.zone) <= 80
                or not isinstance(self.evidence, EvidenceRef)):
            raise ContractError("invalid programme window")
        try:
            zone = ZoneInfo(self.zone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ContractError("unknown programme timezone") from exc
        for value in (self.starts_at, self.ends_at):
            require_instant(value)
            restored = value.astimezone(timezone.utc).astimezone(zone)
            if value.utcoffset() != restored.utcoffset():
                raise ContractError("programme offset does not match local timezone")
        if self.starts_at.astimezone(timezone.utc) >= self.ends_at.astimezone(timezone.utc):
            raise ContractError("programme window must have a positive duration")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict):
            raise ContractError("invalid programme window payload")
        require_version(raw.get("schema_version"))
        fields = {key: value for key, value in raw.items() if key != "schema_version"}
        return parse_fields(cls, fields, edition=Key.parse, kind=WindowKind, state=WindowState,
                            starts_at=datetime.fromisoformat, ends_at=datetime.fromisoformat,
                            evidence=EvidenceRef.parse)

    def to_wire(self):
        return {"schema_version": "1", **wire(self), "starts_at": self.starts_at.isoformat(),
                "ends_at": self.ends_at.isoformat()}


@dataclass(frozen=True, slots=True)
class Upcoming:
    edition: Key
    label: str
    window: Window
    evidence: tuple[EvidenceRef, ...]


def upcoming(
    catalog, access, windows: tuple[Window, ...], *, now: datetime,
    kind: WindowKind, current: Callable[[Window], bool], creative=None,
):
    """Project upcoming performances or still-open application opportunities."""
    require_instant(now)
    if (not isinstance(kind, WindowKind) or not isinstance(windows, tuple) or len(windows) > 5000
            or not callable(current) or any(not isinstance(window, Window) for window in windows)):
        raise ContractError("invalid programme query")
    latest = {}
    conflicts = set()
    for window in sorted(windows, key=lambda row: -row.sequence):
        if window.kind is not kind:
            continue
        previous = latest.setdefault(window.edition, window)
        if previous != window and previous.sequence == window.sequence:
            conflicts.add(window.edition)
    now_utc = now.astimezone(timezone.utc)

    def authorized(window):
        try:
            return current(window) is True and access.evidence(window.evidence)
        except Exception:
            return False

    def project(view):
        rows = []
        for edition, window in latest.items():
            if edition in conflicts or edition not in view.nodes or window.state is not WindowState.SCHEDULED:
                continue
            start = window.starts_at.astimezone(timezone.utc)
            end = window.ends_at.astimezone(timezone.utc)
            if (kind is WindowKind.PERFORMANCE and start < now_utc) or end <= now_utc or not authorized(window):
                continue
            node = view.nodes[edition]
            rows.append(Upcoming(edition, node.label, window, tuple(dict.fromkeys((node.proof.evidence, window.evidence)))))
        return tuple(sorted(rows, key=lambda row: (row.window.starts_at.astimezone(timezone.utc), row.edition)))

    rows = project_current(catalog, access, now.date(), creative, project, tuple)
    return tuple(row for row in rows if authorized(row.window))
