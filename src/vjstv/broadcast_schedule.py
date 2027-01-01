"""Approved, rights-aware playlists for the offline broadcast control plane."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .broadcast import Slot, utc
from .contracts import ContractError, Decision, opaque_id, require_version
from .release_policy import (
    MAX_REVISION,
    ReleaseManifestV2,
    _canonical,
    signature_valid,
    require_digest,
)
from .rights import RightsAction, RightsUse
from .rights_policy import RightsEngine

PURPOSE = "broadcast_schedule"


def wall_time(instant: datetime, zone: str, *, fold: int | None = None):
    """Resolve local wall time to UTC, requiring explicit choices at repeated hours."""
    if (
        not isinstance(instant, datetime)
        or instant.tzinfo is not None
        or (fold is not None and (type(fold) is not int or fold not in (0, 1)))
    ):
        raise ContractError("invalid local schedule clock")
    try:
        location = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise ContractError("invalid schedule time zone") from None
    options = {
        index: utc(instant.replace(tzinfo=location, fold=index))
        for index in range(2)
        if utc(instant.replace(tzinfo=location, fold=index))
        .astimezone(location)
        .replace(tzinfo=None)
        == instant
    }
    distinct = set(options.values())
    if not distinct or (len(distinct) == 2 and fold is None):
        raise ContractError("nonexistent or ambiguous local schedule clock")
    return options[fold] if fold is not None else next(iter(distinct))


@dataclass(frozen=True, slots=True)
class Asset:
    id: str
    sha256: str
    rights: RightsUse

    def __post_init__(self):
        opaque_id(self.id, "broadcast asset")
        require_digest(self.sha256)
        if (
            not isinstance(self.rights, RightsUse)
            or self.rights.scope.action is not RightsAction.BROADCAST
            or self.rights.scope.purpose != PURPOSE
        ):
            raise ContractError("asset requires broadcast-scoped rights")

    def to_wire(self):
        return {"id": self.id, "sha256": self.sha256, "rights": self.rights.to_wire()}

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or raw.keys() != {"id", "sha256", "rights"}:
            raise ContractError("invalid playlist asset fields")
        return cls(raw["id"], raw["sha256"], RightsUse.parse(raw["rights"]))


@dataclass(frozen=True, slots=True)
class Programme:
    id: str
    asset: Asset
    starts_at: datetime
    ends_at: datetime
    priority: int = 0

    def __post_init__(self):
        opaque_id(self.id, "programme")
        object.__setattr__(self, "starts_at", utc(self.starts_at))
        object.__setattr__(self, "ends_at", utc(self.ends_at))
        if (
            not isinstance(self.asset, Asset)
            or self.starts_at >= self.ends_at
            or type(self.priority) is not int
            or not 0 <= self.priority <= 100
        ):
            raise ContractError("invalid programme asset, interval, or priority")

    def to_wire(self):
        return {
            "id": self.id,
            "asset": self.asset.to_wire(),
            "starts_at": self.starts_at.isoformat(),
            "ends_at": self.ends_at.isoformat(),
            "priority": self.priority,
        }

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or raw.keys() != {
            "id",
            "asset",
            "starts_at",
            "ends_at",
            "priority",
        }:
            raise ContractError("invalid programme fields")
        return cls(
            raw["id"],
            Asset.parse(raw["asset"]),
            datetime.fromisoformat(raw["starts_at"]),
            datetime.fromisoformat(raw["ends_at"]),
            raw["priority"],
        )


@dataclass(frozen=True, slots=True)
class Window:
    starts_at: datetime
    ends_at: datetime
    programme: Programme | None

    def slot(self, channel, playlist_digest):
        if self.programme is None:
            return None
        identity = sha256(
            _canonical(
                {
                    "playlist": playlist_digest,
                    "programme": self.programme.id,
                    "start": self.starts_at.isoformat(),
                    "end": self.ends_at.isoformat(),
                }
            )
        )
        return Slot(
            channel,
            self.programme.asset.id,
            self.starts_at,
            self.ends_at,
            True,
            identity.hexdigest(),
        )


@dataclass(frozen=True, slots=True)
class Playlist:
    channel: str
    revision: int
    grant_revision: str
    issued_at: datetime
    expires_at: datetime
    programmes: tuple[Programme, ...]
    fallback: Programme | None = None

    def __post_init__(self):
        opaque_id(self.channel, "playlist channel")
        opaque_id(self.grant_revision, "playlist grant revision")
        object.__setattr__(self, "issued_at", utc(self.issued_at))
        object.__setattr__(self, "expires_at", utc(self.expires_at))
        if (
            type(self.revision) is not int
            or not 1 <= self.revision <= MAX_REVISION
            or self.issued_at >= self.expires_at
            or not isinstance(self.programmes, tuple)
            or not 1 <= len(self.programmes) <= 256
            or any(not isinstance(row, Programme) for row in self.programmes)
            or self.fallback is not None
            and (not isinstance(self.fallback, Programme) or self.fallback.priority != 0)
        ):
            raise ContractError("invalid playlist revision or lifetime")
        entries = self.entries()
        if len({item.id for item in entries}) != len(entries):
            raise ContractError("playlist programme IDs must be unique")
        assets = {}
        by_priority = {}
        for row in entries:
            if (
                not self.issued_at <= row.starts_at < row.ends_at <= self.expires_at
                or row.asset.rights.scope.route != f"/offline/broadcast/{self.channel}"
                or row.asset.rights.agreement_revision != self.grant_revision
            ):
                raise ContractError(
                    "playlist asset scope or interval differs from the signed channel and revision"
                )
            previous = assets.setdefault(row.asset.id, row.asset.sha256)
            if previous != row.asset.sha256:
                raise ContractError("playlist changes the digest of an asset ID")
        for row in self.programmes:
            by_priority.setdefault(row.priority, []).append(row)
        for group in by_priority.values():
            group.sort(key=lambda row: row.starts_at)
            if any(left.ends_at > right.starts_at for left, right in zip(group, group[1:])):
                raise ContractError("overlapping programmes at the same priority")
        object.__setattr__(
            self,
            "programmes",
            tuple(sorted(self.programmes, key=lambda row: (row.starts_at, row.priority, row.id))),
        )

    def entries(self):
        return (*self.programmes, self.fallback) if self.fallback is not None else self.programmes

    def to_wire(self):
        return {
            "schema_version": "1",
            "channel": self.channel,
            "revision": self.revision,
            "grant_revision": self.grant_revision,
            "issued_at": self.issued_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "programmes": [row.to_wire() for row in self.programmes],
            "fallback": self.fallback.to_wire() if self.fallback else None,
        }

    @classmethod
    def parse(cls, raw):
        fields = {
            "schema_version",
            "channel",
            "revision",
            "grant_revision",
            "issued_at",
            "expires_at",
            "programmes",
            "fallback",
        }
        if (
            not isinstance(raw, dict)
            or raw.keys() != fields
            or not isinstance(raw["programmes"], list)
        ):
            raise ContractError("invalid signed playlist fields")
        require_version(raw["schema_version"])
        try:
            return cls(
                raw["channel"],
                raw["revision"],
                raw["grant_revision"],
                datetime.fromisoformat(raw["issued_at"]),
                datetime.fromisoformat(raw["expires_at"]),
                tuple(map(Programme.parse, raw["programmes"])),
                Programme.parse(raw["fallback"]) if raw["fallback"] is not None else None,
            )
        except (ValueError, TypeError):
            raise ContractError("invalid signed playlist values") from None

    @property
    def digest(self):
        return sha256(_canonical(self.to_wire())).hexdigest()

    def windows(self):
        cuts = sorted(
            {
                self.issued_at,
                self.expires_at,
                *(point for row in self.programmes for point in (row.starts_at, row.ends_at)),
            }
        )
        outcomes = []
        for start, end in zip(cuts, cuts[1:]):
            candidates = (row for row in self.programmes if row.starts_at <= start < row.ends_at)
            winner = max(candidates, key=lambda row: row.priority, default=None)
            if outcomes and outcomes[-1].programme == winner:
                outcomes[-1] = replace(outcomes[-1], ends_at=end)
            else:
                outcomes.append(Window(start, end, winner))
        return tuple(outcomes)


class ProgrammeRights:
    def __init__(self, engine: RightsEngine, binding_allowed):
        self.engine = engine
        self.binding_allowed = binding_allowed

    def permits(self, asset: Asset, channel: str, start: datetime, end: datetime):
        if start >= end or asset.rights.scope.route != f"/offline/broadcast/{channel}":
            return False
        try:
            if self.binding_allowed(asset, channel) is not True:
                return False
            grant = self.engine.decide(asset.rights, start)
        except Exception:
            return False
        return (
            grant.result is Decision.ALLOW
            and grant.authorization is not None
            and end <= grant.authorization.expires_at
        )


def _restore_programme(programme: Programme | None, target: Playlist):
    if programme is None:
        return None
    start, end = max(programme.starts_at, target.issued_at), min(programme.ends_at, target.expires_at)
    if start >= end:
        return None
    rights = replace(programme.asset.rights, agreement_revision=target.grant_revision)
    return replace(programme, starts_at=start, ends_at=end, asset=replace(programme.asset, rights=rights))


@dataclass(frozen=True, slots=True)
class AcceptedPlaylist:
    playlist: Playlist
    manifest_sha256: str
    artifact_sha256: str | None = None

    def __post_init__(self):
        if self.artifact_sha256 is None:
            object.__setattr__(self, "artifact_sha256", self.playlist.digest)
        require_digest(self.artifact_sha256)


class PlaylistBook:
    """Atomic per-channel desired revisions in a local simulation ledger."""

    def __init__(self, channels, path: str | Path = ":memory:"):
        self.channels = frozenset(opaque_id(channel, "channel") for channel in channels)
        if not self.channels:
            raise ContractError("playlist book requires configured channels")
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS broadcast_playlists (
            channel TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL, playlist_sha256 TEXT NOT NULL,
            manifest_sha256 TEXT NOT NULL, artifact_sha256 TEXT,
            PRIMARY KEY(channel, revision))""")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(broadcast_playlists)")}
            if "artifact_sha256" not in columns:
                self.db.execute("ALTER TABLE broadcast_playlists ADD COLUMN artifact_sha256 TEXT")

    def close(self):
        self.db.close()

    def head(self, channel):
        if channel not in self.channels:
            raise ContractError("unconfigured channel")
        row = self.db.execute(
            "SELECT revision,payload,playlist_sha256,manifest_sha256,artifact_sha256 FROM broadcast_playlists "
            "WHERE channel=? ORDER BY revision DESC LIMIT 1",
            (channel,),
        ).fetchone()
        return self._accepted(channel, row)

    @staticmethod
    def _accepted(channel, row):
        if row is None:
            return None
        playlist = Playlist.parse(json.loads(row[1]))
        require_digest(row[3])
        if playlist.channel != channel or playlist.revision != row[0] or playlist.digest != row[2]:
            raise ContractError("stored playlist differs from its accepted identity")
        return AcceptedPlaylist(playlist, row[3], row[4])

    def _validate_rollback(self, playlist, manifest, current_revision):
        row = self.db.execute(
            "SELECT revision,payload,playlist_sha256,manifest_sha256,artifact_sha256 FROM broadcast_playlists "
            "WHERE channel=? AND revision=?", (playlist.channel, manifest.restore_revision)
        ).fetchone()
        previous = self._accepted(playlist.channel, row)
        if (previous is None or manifest.rollback_from_revision != current_revision
                or previous.artifact_sha256 != manifest.playlist_digest):
            raise ContractError("rollback does not bind an accepted historical playlist artifact")
        remaining = tuple(
            clipped for programme in previous.playlist.programmes
            if (clipped := _restore_programme(programme, playlist)) is not None
        )
        expected = tuple(sorted(remaining, key=lambda row: (row.starts_at, row.priority, row.id)))
        if (playlist.programmes != expected
                or playlist.fallback != _restore_programme(previous.playlist.fallback, playlist)):
            raise ContractError("rollback must restore the remaining historical programme")

    def stage(
        self,
        playlist: Playlist,
        manifest: ReleaseManifestV2,
        signature: bytes,
        *,
        expected_revision: int,
        now: datetime,
        rights: ProgrammeRights,
        verifier,
        approval_allowed,
    ):
        """Check exact signed artifact and rights before atomically accepting the new desired revision."""
        now = utc(now)
        if (
            not isinstance(playlist, Playlist)
            or not isinstance(manifest, ReleaseManifestV2)
            or type(expected_revision) is not int
            or not 0 <= expected_revision < playlist.revision
            or playlist.channel != manifest.channel
            or playlist.revision != manifest.revision
            or playlist.grant_revision != manifest.grant_revision
            or (manifest.restore_revision is None and playlist.digest != manifest.playlist_digest)
            or playlist.expires_at != utc(manifest.expires_at)
            or playlist.issued_at != utc(manifest.issued_at)
            or not playlist.issued_at <= now < playlist.expires_at
        ):
            raise ContractError("signed manifest does not match the proposed playlist")
        try:
            approved = approval_allowed(manifest, now) is True
        except Exception:
            approved = False
        if not approved or not signature_valid(manifest, signature, verifier):
            raise PermissionError("playlist approval required")
        accepted = AcceptedPlaylist(
            playlist, sha256(manifest.bytes_to_sign()).hexdigest(), manifest.playlist_digest
        )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self.head(playlist.channel)
            revision = current.playlist.revision if current is not None else 0
            replay = current == accepted
            if not replay and revision != expected_revision:
                raise ContractError("playlist compare-and-swap failed")
            if not replay and manifest.rollback_from_revision is not None:
                self._validate_rollback(playlist, manifest, revision)
            if any(
                not rights.permits(
                    row.asset, playlist.channel, max(now, row.starts_at), row.ends_at
                )
                for row in playlist.entries()
                if row.ends_at > now
            ):
                raise PermissionError(
                    "programme has no current rights covering its remaining window"
                )
            if replay:
                return current
            self.db.execute(
                "INSERT INTO broadcast_playlists VALUES (?,?,?,?,?,?)",
                (
                    playlist.channel,
                    playlist.revision,
                    json.dumps(playlist.to_wire(), sort_keys=True),
                    playlist.digest,
                    accepted.manifest_sha256,
                    accepted.artifact_sha256,
                ),
            )
        return accepted
