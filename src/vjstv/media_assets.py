"""Private physical asset metadata and immutable transformation lineage."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
import json
from types import MappingProxyType

from .contracts import ContractError, EvidenceRef, Visibility, opaque_id, require_version
from .media import MediaFormat, MediaState, RenditionRole, by_id, positive
from .media_catalog import MAX_RECORDS, Catalogue, _array, _format, _wire, parse_record
from .release_policy import require_digest
from .rights import require_instant


def canonical_digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


class StorageClass(StrEnum):
    ORIGINAL = "original"
    QUARANTINE = "quarantine"
    WORKING = "working"
    DELIVERY = "delivery"
    PRESERVATION = "preservation"


class AssetKind(StrEnum):
    VIDEO = "video"
    IMAGE = "image"
    AUDIO = "audio"
    CAPTIONS = "captions"
    TRANSCRIPT = "transcript"
    PROJECT = "project"
    LICENSE = "license"
    PACK = "pack"


@dataclass(frozen=True, slots=True)
class Integrity:
    sha256: str
    bytes: int

    def __post_init__(self):
        require_digest(self.sha256)
        positive(self.bytes, "asset byte count")


@dataclass(frozen=True, slots=True)
class AccessScope:
    permission_domain: str
    grant_id: str
    grant_revision: str
    visibility: Visibility
    encryption_class: str

    def __post_init__(self):
        for name in ("permission_domain", "grant_id", "grant_revision"):
            opaque_id(getattr(self,name),name)
        if not isinstance(self.visibility,Visibility) or self.encryption_class not in (
                "host_managed", "provider_managed", "operator_key"):
            raise ContractError("invalid asset access or encryption class")

    @property
    def partition(self) -> str:
        return canonical_digest({"schema_version":"1", **asdict(self)})


@dataclass(frozen=True, slots=True)
class ObjectRef:
    scope: AccessScope
    storage_class: StorageClass
    integrity: Integrity

    def __post_init__(self):
        if (not isinstance(self.scope,AccessScope) or not isinstance(self.storage_class,StorageClass)
                or not isinstance(self.integrity,Integrity)):
            raise ContractError("invalid content-addressed object reference")


@dataclass(frozen=True, slots=True)
class ParentAsset:
    asset_id: str
    sha256: str

    def __post_init__(self):
        opaque_id(self.asset_id,"input asset")
        require_digest(self.sha256)


@dataclass(frozen=True, slots=True)
class Transformation:
    recipe_id: str
    recipe_revision: str
    recipe_digest: str
    tool_version: str
    parents: tuple[ParentAsset, ...]
    evidence: EvidenceRef

    def __post_init__(self):
        for key in ("recipe_id","recipe_revision","tool_version"):
            opaque_id(getattr(self,key),key)
        require_digest(self.recipe_digest)
        if (not isinstance(self.parents,tuple) or not 1 <= len(self.parents) <= 16
                or any(not isinstance(parent,ParentAsset) for parent in self.parents)
                or len({parent.asset_id for parent in self.parents}) != len(self.parents)
                or not isinstance(self.evidence,EvidenceRef)):
            raise ContractError("invalid transformation lineage")


@dataclass(frozen=True, slots=True)
class Asset:
    asset_id: str
    recording_id: str
    kind: AssetKind
    object: ObjectRef
    created_at: datetime
    evidence: EvidenceRef
    transformation: Transformation | None = None
    format: MediaFormat | None = None
    retain_until: datetime | None = None
    legal_hold: bool = False
    state: MediaState = MediaState.ACTIVE

    def __post_init__(self):
        opaque_id(self.asset_id,"asset ID")
        opaque_id(self.recording_id,"recording ID")
        require_instant(self.created_at)
        if self.retain_until is not None:
            require_instant(self.retain_until)
            if self.retain_until < self.created_at:
                raise ContractError("retention predates asset creation")
        if (not isinstance(self.kind,AssetKind) or not isinstance(self.object,ObjectRef)
                or not isinstance(self.evidence,EvidenceRef) or type(self.legal_hold) is not bool
                or not isinstance(self.state,MediaState)
                or (self.format is not None and not isinstance(self.format,MediaFormat))):
            raise ContractError("invalid asset metadata")
        if self.transformation is not None and (not isinstance(self.transformation,Transformation)
                or self.object.storage_class is StorageClass.ORIGINAL):
            raise ContractError("invalid original/derived relationship")
        if self.transformation is None and self.object.storage_class in (StorageClass.WORKING,StorageClass.DELIVERY):
            raise ContractError("working and delivery assets require parent lineage")
        if self.kind is AssetKind.AUDIO and self.format and self.format.video:
            raise ContractError("audio asset has a video stream")

    def eligible_for_purge(self, now: datetime) -> bool:
        """An owner still needs separate authorization to perform any destructive operation."""
        require_instant(now)
        return (self.state is MediaState.DELETED and not self.legal_hold and self.retain_until is not None
                and now >= self.retain_until)

    def to_wire(self):
        raw = asdict(self)
        raw["created_at"] = self.created_at.astimezone(timezone.utc).isoformat()
        raw["retain_until"] = self.retain_until.astimezone(timezone.utc).isoformat() if self.retain_until else None
        return _wire(raw)

    @property
    def digest(self):
        return canonical_digest({"schema_version":"1", **self.to_wire()})

    @classmethod
    def parse(cls, raw):
        return parse_record(cls,raw,kind=AssetKind,object=parse_object,created_at=datetime.fromisoformat,
                            retain_until=datetime.fromisoformat,evidence=EvidenceRef.parse,state=MediaState,
                            format=_format,transformation=_transform)


def parse_object(raw):
    return parse_record(ObjectRef,raw,scope=lambda item: parse_record(AccessScope,item,visibility=Visibility),
                        storage_class=StorageClass,integrity=lambda item: parse_record(Integrity,item))


def _transform(raw):
    return parse_record(Transformation,raw,evidence=EvidenceRef.parse,
                        parents=lambda items:tuple(parse_record(ParentAsset,item) for item in _array(items)))


def _different(left, right, *, except_fields=()):
    return any(getattr(left,row.name) is not None and getattr(right,row.name) is not None
               and getattr(left,row.name) != getattr(right,row.name) for row in fields(left) if row.name not in except_fields)


def _format_conflict(left, right):
    if left is None or right is None:
        return False
    if _different(left,right,except_fields=("video","audio","provenance")):
        return True
    if left.video is not None and right.video is not None:
        if left.video.fps is not None and right.video.fps is not None and left.video.fps != right.video.fps:
            return True
        if _different(left.video,right.video,except_fields=("fps_num","fps_den")):
            return True
    return (left.audio is not None and right.audio is not None
            and (len(left.audio) != len(right.audio) or any(_different(a,b) for a,b in zip(left.audio,right.audio))))


_ROLES = {RenditionRole.PLAYBACK:{AssetKind.VIDEO,AssetKind.AUDIO},RenditionRole.PREVIEW:{AssetKind.VIDEO,AssetKind.AUDIO},
          RenditionRole.AUDIO:{AssetKind.AUDIO}, RenditionRole.POSTER:{AssetKind.IMAGE},
          RenditionRole.CAPTIONS:{AssetKind.CAPTIONS}, RenditionRole.TRANSCRIPT:{AssetKind.TRANSCRIPT}}


class AssetCatalogue:
    """Validate complete lineage before a private batch can be restored or served."""

    def __init__(self, catalogue: Catalogue, assets: tuple[Asset, ...]):
        if (not isinstance(catalogue,Catalogue) or not isinstance(assets,tuple) or len(assets) > MAX_RECORDS
                or any(not isinstance(asset,Asset) for asset in assets)):
            raise ContractError("invalid asset catalogue")
        self.assets = MappingProxyType(by_id(assets,"asset_id"))
        works = by_id(catalogue.works,"work_id")
        performances = by_id(catalogue.performances,"performance_id")
        recordings = by_id(catalogue.recordings,"recording_id")
        recording_active = {}
        for key,recording in recordings.items():
            performance = performances[recording.performance_id]
            recording_active[key] = all(item.state is MediaState.ACTIVE for item in (recording,performance,works[performance.work_id]))
        graph = TopologicalSorter()
        for asset in assets:
            if asset.recording_id not in recordings:
                raise ContractError("missing asset recording")
            graph.add(asset.asset_id)
            for parent in self.parents(asset):
                original = self.assets.get(parent.asset_id)
                if original is None or original.object.integrity.sha256 != parent.sha256:
                    raise ContractError("missing asset parent or mismatched parent digest")
                if (original.recording_id != asset.recording_id or original.object.scope != asset.object.scope
                        or original.created_at > asset.created_at):
                    raise ContractError("incompatible asset parent or permission scope")
                graph.add(asset.asset_id,parent.asset_id)
        live = set()
        try:
            for key in graph.static_order():
                asset = self.assets[key]
                if (asset.state is MediaState.ACTIVE and recording_active[asset.recording_id]
                        and all(parent.asset_id in live for parent in self.parents(asset))):
                    live.add(key)
        except CycleError:
            raise ContractError("asset lineage cycle") from None
        self._live = frozenset(live)
        editions = by_id(catalogue.editions,"edition_id")
        for item in catalogue.renditions:
            asset = self.assets.get(item.asset_id)
            if (asset is None or asset.recording_id != editions[item.edition_id].recording_id
                    or asset.kind not in _ROLES[item.role] or _format_conflict(asset.format,item.format)):
                raise ContractError("incompatible rendition asset")

    @staticmethod
    def parents(asset):
        return asset.transformation.parents if asset.transformation else ()

    def active_asset(self, asset_id: str) -> Asset | None:
        opaque_id(asset_id,"asset ID")
        return self.assets[asset_id] if asset_id in self._live else None

    @classmethod
    def parse(cls, catalogue, raw):
        if not isinstance(raw,Mapping) or raw.keys() != {"schema_version","assets"}:
            raise ContractError("invalid asset manifest fields")
        require_version(raw["schema_version"])
        return cls(catalogue,tuple(Asset.parse(item) for item in _array(raw["assets"])))

    def to_wire(self):
        return {"schema_version":"1","assets":[self.assets[key].to_wire() for key in sorted(self.assets)]}
