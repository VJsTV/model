"""Optional, offline public references with independently scoped embed decisions."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
import re
from urllib.parse import unquote, urlsplit

from ..contracts import ContractError, EvidenceRef, Visibility, _wire_object, require_version
from ..rights import require_instant
from .assets import ids


class Relation(StrEnum):
    ARTICLE = "article"
    RESEARCH = "research"


class Status(StrEnum):
    ACTIVE = "active"
    REMOVED = "removed"
    UNAVAILABLE = "unavailable"


def _url_text(value):
    if (
        not isinstance(value, str) or not 1 <= len(value) <= 512
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
    ):
        raise ContractError("invalid editorial URL")


def _allowlisted(url: str, hosts: frozenset[str]) -> bool:
    try:
        _url_text(url)
        parsed = urlsplit(url)
        path = unquote(parsed.path, errors="strict")
        return (
            parsed.scheme == "https" and parsed.hostname in hosts and parsed.netloc == parsed.hostname
            and not parsed.query and not parsed.fragment and path.startswith("/")
            and not path.startswith("//") and not ({".", ".."} & set(path.split("/")))
            and not any(char in path for char in "\\?#%")
            and all(32 < ord(char) < 127 for char in path)
        )
    except (ValueError, UnicodeError):
        return False


@dataclass(frozen=True, slots=True)
class ExternalReference:
    namespace: str
    reference_id: str
    sequence: int
    asset_id: str
    asset_revision: str
    creator_id: str
    public_id: str | None
    relation: Relation
    status: Status
    url: str
    checked_url: str
    checked_at: datetime
    expires_at: datetime
    evidence: EvidenceRef

    def __post_init__(self):
        ids(self.namespace, self.reference_id, self.asset_id, self.asset_revision, self.creator_id)
        if self.public_id is not None:
            ids(self.public_id)
        require_instant(self.checked_at)
        require_instant(self.expires_at)
        _url_text(self.url)
        _url_text(self.checked_url)
        if (
            type(self.sequence) is not int or not 1 <= self.sequence < 2**53
            or not isinstance(self.status, Status) or not isinstance(self.relation, Relation)
            or not isinstance(self.evidence, EvidenceRef) or self.checked_at >= self.expires_at
        ):
            raise ContractError("invalid editorial reference")

    def to_wire(self) -> dict:
        return {
            "schema_version": "1", "allowed_action": "link", **asdict(self),
            "checked_at": self.checked_at.isoformat(), "expires_at": self.expires_at.isoformat(),
        }

    @classmethod
    def parse(cls, raw: Mapping) -> ExternalReference:
        _wire_object(raw, {
            "schema_version", "allowed_action", "namespace", "reference_id", "sequence", "asset_id", "asset_revision",
            "creator_id", "public_id", "relation", "status", "url", "checked_url", "checked_at",
            "expires_at", "evidence",
        })
        require_version(raw["schema_version"])
        if raw["allowed_action"] != "link":
            raise ContractError("editorial reference requires a link-only action")
        fields = {key: value for key, value in raw.items() if key not in {"schema_version", "allowed_action"}}
        try:
            fields["checked_at"] = datetime.fromisoformat(fields["checked_at"])
            fields["expires_at"] = datetime.fromisoformat(fields["expires_at"])
            fields["evidence"] = EvidenceRef.parse(fields["evidence"])
            fields["relation"] = Relation(fields["relation"])
            fields["status"] = Status(fields["status"])
            return cls(**fields)
        except (ValueError, TypeError):
            raise ContractError("invalid editorial reference") from None


@dataclass(frozen=True, slots=True)
class EmbedGrant:
    grant_id: str
    namespace: str
    reference_id: str
    sequence: int
    exact_url: str
    asset_id: str
    asset_revision: str
    expires_at: datetime
    evidence: EvidenceRef

    def __post_init__(self):
        ids(self.grant_id, self.namespace, self.reference_id, self.asset_id, self.asset_revision)
        _url_text(self.exact_url)
        require_instant(self.expires_at)
        if type(self.sequence) is not int or not 1 <= self.sequence < 2**53 or not isinstance(self.evidence, EvidenceRef):
            raise ContractError("invalid independent editorial embed grant")


class EditorialLinks:
    """Consume only local public snapshots. There is no publisher client."""

    def __init__(
        self, read_snapshot: Callable[[], Iterable[ExternalReference]] | None, *,
        publishers: Mapping[str, frozenset[str]], evidence_allowed: Callable[[EvidenceRef], bool],
        clock: Callable[[], datetime], reference_current: Callable[[ExternalReference], bool],
        max_age: timedelta = timedelta(days=7),
        embed_allowed: Callable[[EmbedGrant, ExternalReference], bool] | None = None,
    ):
        if not isinstance(max_age, timedelta) or not timedelta(0) < max_age <= timedelta(days=30):
            raise ContractError("invalid external reference freshness policy")
        for namespace, hosts in publishers.items():
            ids(namespace)
            if not isinstance(hosts, frozenset) or any(
                not isinstance(host, str) or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
                for host in hosts
            ):
                raise ContractError("the publisher policy requires exact HTTPS host names")
        self._publishers = dict(publishers)
        self._read_snapshot = read_snapshot
        self._admit = evidence_allowed
        self._clock = clock
        if not callable(reference_current):
            raise ContractError("editorial references require a live revision authority")
        self._reference_current = reference_current
        self._max_age = max_age
        self._embed_allowed = embed_allowed

    def _proof(self, evidence):
        return evidence.reviewed and evidence.classification is Visibility.PUBLIC and self._admit(evidence) is True

    def _authorized(self, row):
        try:
            now = self._clock()
            return (row.checked_at <= now < row.expires_at and now - row.checked_at <= self._max_age
                    and self._reference_current(row) is True and self._proof(row.evidence))
        except Exception:
            return False

    def _current(self):
        if self._read_snapshot is None:
            return ()
        latest = {}
        conflicted = set()
        try:
            for position, row in enumerate(self._read_snapshot(), start=1):
                if position > 10_000 or not isinstance(row, ExternalReference):
                    return ()
                key = row.namespace, row.reference_id
                previous = latest.get(key)
                if previous is None or row.sequence > previous.sequence:
                    latest[key] = row
                    conflicted.discard(key)
                elif row.sequence == previous.sequence and row != previous:
                    conflicted.add(key)
            return tuple(
                row for key, row in sorted(latest.items())
                if key not in conflicted and row.status is Status.ACTIVE
                and (hosts := self._publishers.get(row.namespace)) is not None
                and _allowlisted(row.url, hosts) and _allowlisted(row.checked_url, hosts)
                and self._authorized(row)
            )
        except Exception:
            return ()

    def project(self, discovery: dict) -> dict:
        """Attach current link-only results through a versioned optional envelope."""
        require_version(discovery["schema_version"])
        displayed = {
            (hit["asset"]["asset_id"], hit["asset"]["revision"], hit["asset"]["creator_id"])
            for lane in ("organic", "promoted") for hit in discovery[lane]
        }
        links = [
            {
                "asset_id": row.asset_id, "asset_revision": row.asset_revision,
                "reference_id": row.reference_id, "sequence": row.sequence,
                "namespace": row.namespace, "public_id": row.public_id, "relation": row.relation.value,
                "url": row.checked_url, "action": "link", "expires_at": row.expires_at.isoformat(),
                "evidence_id": row.evidence.evidence_id, "source_revision": row.evidence.source_revision,
            }
            for row in self._current() if (row.asset_id, row.asset_revision, row.creator_id) in displayed
            and self._authorized(row)
        ]
        return {"schema_version": "1", "discovery": discovery, "editorial_links": links}

    def may_embed(self, grant: EmbedGrant) -> bool:
        """Check an independently issued embed grant. This method never embeds content."""
        if not isinstance(grant, EmbedGrant) or self._embed_allowed is None:
            return False
        for row in self._current():
            if (row.namespace, row.reference_id, row.sequence, row.checked_url, row.asset_id, row.asset_revision) != (
                grant.namespace, grant.reference_id, grant.sequence, grant.exact_url, grant.asset_id, grant.asset_revision
            ):
                continue
            try:
                return (
                    self._clock() < min(grant.expires_at, row.expires_at) and self._proof(grant.evidence)
                    and self._embed_allowed(grant, row) is True
                    and self._authorized(row)
                )
            except Exception:
                return False
        return False
