"""Versioned digital releases and isolated verification of licensed objects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from hashlib import sha256
import json
import re
from typing import ContextManager, Protocol, BinaryIO

from ..contracts import ContractError, Decision, EvidenceRef, Visibility, opaque_id
from ..rights import RightsAction, RightsScope, RightsUse, require_instant
from ..rights_policy import RightsAuthorization, RightsEngine


class Kind(StrEnum):
    LOOP = "loop"
    TEXTURE = "texture"
    SHADER = "shader"
    PROJECT = "project"
    AUDIOVISUAL = "audiovisual"


class State(StrEnum):
    ACTIVE = "active"
    UNAVAILABLE = "unavailable"
    WITHDRAWN = "withdrawn"


class Use(StrEnum):
    PREVIEW = "preview"
    DOWNLOAD = "download"


def ids(*values: str) -> None:
    for value in values:
        opaque_id(value, "catalogue identifier")


def text(value: str, limit: int) -> None:
    if (
        not isinstance(value, str) or not value.strip() or len(value) > limit
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ContractError("invalid catalogue text")


def _version(version: tuple[int, ...]) -> None:
    if (
        not isinstance(version, tuple) or len(version) != 3
        or any(type(item) is not int or not 0 <= item <= 99999 for item in version)
    ):
        raise ContractError("compatibility uses a numeric major/minor/patch tuple")


@dataclass(frozen=True, slots=True)
class Compatibility:
    application: str
    minimum: tuple[int, int, int]
    before: tuple[int, int, int] | None = None

    def __post_init__(self):
        ids(self.application)
        _version(self.minimum)
        if self.before is not None:
            _version(self.before)
            if self.minimum >= self.before:
                raise ContractError("empty compatibility range")

    def supports(self, application: str, version: tuple[int, int, int]) -> bool:
        ids(application)
        _version(version)
        return self.application == application and self.minimum <= version and (
            self.before is None or version < self.before
        )


@dataclass(frozen=True, slots=True)
class Technical:
    format: str
    codec: str | None = None
    size: tuple[int, int] | None = None
    duration_ms: int | None = None
    fps: tuple[int, int] | None = None
    alpha: bool | None = None
    seamless: bool | None = None
    compatibility: tuple[Compatibility, ...] = ()

    def __post_init__(self):
        ids(self.format)
        if self.codec is not None:
            ids(self.codec)
        for pair in (self.size, self.fps):
            if pair is not None and (
                not isinstance(pair, tuple) or len(pair) != 2
                or any(type(value) is not int or not 1 <= value <= 1_000_000 for value in pair)
            ):
                raise ContractError("invalid dimensions or rational frame rate")
        if self.duration_ms is not None and (
            type(self.duration_ms) is not int or self.duration_ms <= 0
        ):
            raise ContractError("invalid asset duration")
        if any(value is not None and type(value) is not bool for value in (self.alpha, self.seamless)):
            raise ContractError("invalid alpha or loop metadata")
        if (
            not isinstance(self.compatibility, tuple) or len(self.compatibility) > 20
            or any(not isinstance(item, Compatibility) for item in self.compatibility)
            or len(set(self.compatibility)) != len(self.compatibility)
        ):
            raise ContractError("invalid compatibility metadata")


@dataclass(frozen=True, slots=True)
class ObjectSpec:
    object_id: str = field(repr=False)
    rendition_id: str
    revision: str
    digest: str
    bytes: int

    def __post_init__(self):
        ids(self.object_id, self.rendition_id, self.revision)
        if (
            not isinstance(self.digest, str) or re.fullmatch(r"[a-f0-9]{64}", self.digest) is None
            or type(self.bytes) is not int or not 1 <= self.bytes <= 1 << 40
        ):
            raise ContractError("invalid object integrity pin")


@dataclass(frozen=True, slots=True)
class Asset:
    asset_id: str
    revision: str
    creator_id: str
    edition_id: str
    title: str
    description: str
    kind: Kind
    technical: Technical
    evidence: EvidenceRef
    download: ObjectSpec = field(repr=False)
    preview: ObjectSpec | None = field(default=None, repr=False)
    themes: tuple[str, ...] = ()
    state: State = State.ACTIVE

    def __post_init__(self):
        ids(self.asset_id, self.revision, self.creator_id, self.edition_id)
        text(self.title, 160)
        text(self.description, 1000)
        if not (
            isinstance(self.kind, Kind) and isinstance(self.state, State)
            and isinstance(self.technical, Technical) and isinstance(self.evidence, EvidenceRef)
            and isinstance(self.download, ObjectSpec)
            and (self.preview is None or isinstance(self.preview, ObjectSpec))
            and isinstance(self.themes, tuple) and len(self.themes) <= 16
        ):
            raise ContractError("invalid asset record")
        for topic in self.themes:
            text(topic, 80)
        if self.preview is not None and (
            self.preview.object_id == self.download.object_id
            or self.preview.rendition_id == self.download.rendition_id
            or self.preview.digest == self.download.digest
        ):
            raise ContractError("preview requires a separate derivative")
        technical = self.technical
        if self.kind is Kind.LOOP and not (
            technical.size and technical.fps and technical.duration_ms and technical.codec
        ):
            raise ContractError("loop timing, codec and geometry are required")
        if self.kind is Kind.TEXTURE and technical.size is None:
            raise ContractError("texture dimensions are required")
        if self.kind in {Kind.SHADER, Kind.PROJECT} and not technical.compatibility:
            raise ContractError("project and shader files require declared compatibility")

    def metadata(self) -> dict:
        return {
            "schema_version": "1",
            "asset_id": self.asset_id,
            "revision": self.revision,
            "creator_id": self.creator_id,
            "edition_id": self.edition_id,
            "title": self.title,
            "description": self.description,
            "kind": self.kind.value,
            "technical": asdict(self.technical),
            "download_bytes": self.download.bytes,
            "themes": self.themes,
            "evidence": asdict(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class Pack:
    pack_id: str
    slug: str
    revision: str
    license_revision: str
    agreement_revision: str
    price_minor: int
    currency: str
    assets: tuple[Asset, ...]
    state: State = State.ACTIVE

    def __post_init__(self):
        ids(self.pack_id, self.revision, self.license_revision, self.agreement_revision)
        if (
            not isinstance(self.slug, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", self.slug)
            or len(self.slug) > 100 or not isinstance(self.currency, str)
            or not re.fullmatch(r"[A-Z]{3}", self.currency)
            or type(self.price_minor) is not int or not 1 <= self.price_minor <= 100_000_000
            or not isinstance(self.state, State)
            or not isinstance(self.assets, tuple) or not 1 <= len(self.assets) <= 100
            or any(not isinstance(asset, Asset) for asset in self.assets)
            or len({asset.asset_id for asset in self.assets}) != len(self.assets)
        ):
            raise ContractError("invalid release catalogue pack")

    @property
    def product_id(self) -> str:
        # The existing commerce simulator treats this value as an immutable SKU.
        assets = sorted((a.asset_id, a.revision, a.edition_id, a.download.rendition_id,
                         a.download.revision, a.download.digest, a.download.bytes) for a in self.assets)
        record = (self.pack_id, self.slug, self.revision, self.license_revision, self.agreement_revision,
                  self.price_minor, self.currency, assets)
        return "pack:" + sha256(json.dumps(record, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Inventory:
    packs: tuple[Pack, ...]

    def __post_init__(self):
        if not isinstance(self.packs, tuple) or any(not isinstance(pack, Pack) for pack in self.packs):
            raise ContractError("invalid catalogue snapshot")
        for values in (
            [pack.pack_id for pack in self.packs],
            [pack.slug for pack in self.packs],
            [asset.asset_id for pack in self.packs for asset in pack.assets],
        ):
            if len(values) != len(set(values)):
                raise ContractError("duplicate active catalogue identifier")


class CommerceEntitlement(Protocol):
    entitlement_id: str
    product_id: str
    license_revision: str
    expires_at: datetime


class CommerceReader(Protocol):
    def read_entitlement(self, order_id: str, authenticated_buyer: str, now: datetime
                         ) -> CommerceEntitlement | None: ...


class AccessDenied(PermissionError):
    def __init__(self):
        super().__init__("digital asset unavailable")


@dataclass(frozen=True, slots=True)
class Request:
    slug: str
    asset_id: str
    territory: str
    use: Use
    order_id: str | None = field(default=None, repr=False)
    buyer_id: str | None = field(default=None, repr=False)

    def __post_init__(self):
        ids(self.slug, self.asset_id)
        if not isinstance(self.territory, str) or not re.fullmatch(r"[A-Z]{2}", self.territory):
            raise ContractError("territory must be a country code")
        if self.use is Use.DOWNLOAD:
            ids(self.order_id, self.buyer_id)
        elif self.use is not Use.PREVIEW or self.order_id is not None or self.buyer_id is not None:
            raise ContractError("invalid preview or download request")


@dataclass(frozen=True, slots=True)
class Permit:
    request: Request
    product_id: str
    asset_revision: str
    object: ObjectSpec = field(repr=False)
    rights: RightsAuthorization = field(repr=False)
    entitlement_id: str | None
    expires_at: datetime


class Catalogue:
    def __init__(
        self, read_inventory: Callable[[], Inventory], rights: RightsEngine,
        admit: Callable[[EvidenceRef], bool], *,
        licensee_id: str, clock: Callable[[], datetime], commerce: CommerceReader | None = None,
    ):
        ids(licensee_id)
        self._read_inventory = read_inventory
        self._rights = rights
        self._admit = admit
        self._licensee = licensee_id
        self._clock = clock
        self._commerce = commerce

    @staticmethod
    def _find(inventory, slug, asset_id):
        return next(((pack, asset) for pack in inventory.packs if pack.slug == slug
                     for asset in pack.assets if asset.asset_id == asset_id), None)

    def _eligible(self, pack, asset):
        ref = asset.evidence
        if pack.state is not State.ACTIVE or asset.state is not State.ACTIVE:
            return False
        return self.evidence_current(ref)

    def evidence_current(self, ref: EvidenceRef) -> bool:
        if not isinstance(ref, EvidenceRef) or not ref.reviewed or ref.classification is not Visibility.PUBLIC:
            return False
        try:
            return self._admit(ref) is True
        except Exception:
            return False

    def _rights_use(self, pack, asset, territory, use) -> RightsUse | None:
        preview = use is Use.PREVIEW
        obj = asset.preview if preview else asset.download
        if obj is None:
            return None
        return RightsUse(
            RightsScope(self._licensee, asset.edition_id, obj.rendition_id, obj.revision,
                        "catalogue-preview" if preview else "catalogue-download",
                        RightsAction.VIEW if preview else RightsAction.DOWNLOAD,
                        "digital-asset-preview" if preview else "digital-asset-download"),
            territory, pack.agreement_revision,
        )

    def _entitlement(self, request, pack, now) -> tuple[str, datetime] | None:
        if self._commerce is None:
            return None
        try:
            item = self._commerce.read_entitlement(request.order_id, request.buyer_id, now)
            if item is not None and (item.product_id, item.license_revision) == (
                pack.product_id, pack.license_revision
            ):
                ids(item.entitlement_id)
                require_instant(item.expires_at)
                if now < item.expires_at:
                    return item.entitlement_id, item.expires_at
        except Exception:
            return None
        return None

    def visible(self, territory: str) -> tuple[tuple[str, Asset], ...]:
        """Approved preview eligibility precedes text, vector and graph candidate search."""
        if not isinstance(territory, str) or not re.fullmatch(r"[A-Z]{2}", territory):
            raise ContractError("territory must be a country code")
        inventory = self._read_inventory()
        now = self._clock()
        return tuple(
            (pack.slug, asset) for pack in inventory.packs for asset in pack.assets
            if self._eligible(pack, asset)
            and (rights := self._rights_use(pack, asset, territory, Use.PREVIEW)) is not None
            and self._rights.decide(rights, now).result is Decision.ALLOW
        )

    def authorize(self, request: Request) -> Permit:
        if not isinstance(request, Request):
            raise ContractError("invalid asset access request")
        pair = self._find(self._read_inventory(), request.slug, request.asset_id)
        if pair is None or not self._eligible(*pair):
            raise AccessDenied()
        pack, asset = pair
        rights_use = self._rights_use(pack, asset, request.territory, request.use)
        if rights_use is None:
            raise AccessDenied()
        now = self._clock()
        right = self._rights.decide(rights_use, now).authorization
        if right is None:
            raise AccessDenied()
        if request.use is Use.DOWNLOAD:
            entitlement = self._entitlement(request, pack, now)
            if entitlement is None:
                raise AccessDenied()
            entitlement_id, expiry = entitlement
        else:
            entitlement_id, expiry = None, right.expires_at
        if (
            self._find(self._read_inventory(), request.slug, request.asset_id) != pair
            or not self._eligible(*pair) or not self._rights.revalidate(right, self._clock())
            or self._clock() >= expiry
        ):
            raise AccessDenied()
        obj = asset.preview if request.use is Use.PREVIEW else asset.download
        return Permit(request, pack.product_id, asset.revision, obj, right, entitlement_id,
                      min(expiry, right.expires_at))

    def verify_object(self, permit: Permit, open_blob: Callable[[str], ContextManager[BinaryIO]]) -> dict:
        """Verify an isolated object and return a symbolic receipt carrying no delivery URL."""
        if not isinstance(permit, Permit) or self.authorize(permit.request) != permit:
            raise AccessDenied()
        digest = sha256()
        remaining = permit.object.bytes
        try:
            with open_blob(permit.object.object_id) as stream:
                while remaining:
                    data = stream.read(min(remaining, 1 << 20))
                    if not isinstance(data, bytes) or not data or len(data) > remaining:
                        raise AccessDenied()
                    digest.update(data)
                    remaining -= len(data)
                if stream.read(1) != b"" or digest.hexdigest() != permit.object.digest:
                    raise AccessDenied()
        except OSError:
            raise AccessDenied() from None
        if self.authorize(permit.request) != permit:
            raise AccessDenied()
        return {
            "schema_version": "1", "asset_id": permit.request.asset_id,
            "asset_revision": permit.asset_revision, "use": permit.request.use.value,
            "entitlement_id": permit.entitlement_id, "expires_at": permit.expires_at.isoformat(),
        }
