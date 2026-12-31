"""Scoped multipart assembly and reproducible offline restore verification."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import BinaryIO

from .contracts import ContractError, opaque_id, require_version
from .media import positive
from .media_assets import Asset, AssetCatalogue, Integrity, ObjectRef, StorageClass, canonical_digest
from .media_catalog import _array, parse_record
from .media_storage import BackupReader, IntegrityError, ObjectStore, copy_verified
from .release_policy import require_digest
from .rights import require_instant

MAX_RESTORE_ENTRIES = 1024
MAX_PARTS = 10000
DEFAULT_STAGING_BYTES = 16 * 1024**3


class AssetAuthority:
    """Always resolve the active immutable asset against current media and rights state."""

    def __init__(self, catalogue: Callable[[],AssetCatalogue], allowed: Callable[[Asset,str],bool]):
        self.catalogue = catalogue
        self.allowed = allowed

    def resolve(self, asset_id, expected, purpose):
        try:
            asset = self.catalogue().active_asset(asset_id)
            if asset is not None and asset.digest == expected and self.allowed(asset,purpose) is True:
                return asset
        except Exception:
            return None
        return None


@dataclass(frozen=True, slots=True)
class RestoreEntry:
    asset_id: str
    metadata_digest: str

    def __post_init__(self):
        opaque_id(self.asset_id,"restore asset ID")
        require_digest(self.metadata_digest)


@dataclass(frozen=True, slots=True)
class RestoreManifest:
    restore_id: str
    entries: tuple[RestoreEntry, ...]

    def __post_init__(self):
        opaque_id(self.restore_id,"restore ID")
        if (not isinstance(self.entries,tuple) or not 1 <= len(self.entries) <= MAX_RESTORE_ENTRIES
                or any(not isinstance(entry,RestoreEntry) for entry in self.entries)
                or len({entry.asset_id for entry in self.entries}) != len(self.entries)):
            raise ContractError("invalid restore entries")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw,Mapping) or raw.keys() != {"schema_version","restore_id","entries"}:
            raise ContractError("invalid restore manifest")
        require_version(raw["schema_version"])
        entries = _array(raw["entries"])
        if len(entries) > MAX_RESTORE_ENTRIES:
            raise ContractError("restore batch exceeds entry budget")
        return cls(raw["restore_id"],tuple(parse_record(RestoreEntry,entry) for entry in entries))

    @classmethod
    def capture(cls, restore_id, asset_ids: tuple[str, ...], current: AssetCatalogue):
        """Pin the requested assets and the transitive parent closure."""
        if not isinstance(asset_ids,tuple) or not 1 <= len(asset_ids) <= MAX_RESTORE_ENTRIES:
            raise ContractError("invalid restore asset list")
        entries = {}
        pending = list(asset_ids)
        while pending:
            key = pending.pop()
            if key in entries:
                continue
            asset = current.active_asset(key)
            if asset is None:
                raise ContractError("restore asset or parent is inactive")
            entries[key] = RestoreEntry(key,asset.digest)
            if len(entries) > MAX_RESTORE_ENTRIES:
                raise ContractError("restore lineage exceeds entry budget")
            pending.extend(parent.asset_id for parent in current.parents(asset))
        return cls(restore_id,tuple(entries[key] for key in sorted(entries)))

    def to_wire(self):
        return {"schema_version":"1","restore_id":self.restore_id,"entries":[asdict(entry) for entry in self.entries]}

    @property
    def digest(self):
        return canonical_digest(self.to_wire())


@dataclass(frozen=True, slots=True)
class RestoreReceipt:
    restore_id: str
    manifest_digest: str
    status: str
    reason: str
    verified_count: int
    staged_count: int
    verified_bytes: int
    observed_at: datetime

    def to_wire(self):
        return {"schema_version":"1", **asdict(self), "observed_at":self.observed_at.astimezone(timezone.utc).isoformat()}


def _authorized_entries(manifest, authority, purpose):
    resolved = {}
    for entry in manifest.entries:
        asset = authority.resolve(entry.asset_id,entry.metadata_digest,purpose)
        if asset is None:
            raise PermissionError("restore authorization changed")
        resolved[entry.asset_id] = asset
    if any(parent.asset_id not in resolved for asset in resolved.values() for parent in AssetCatalogue.parents(asset)):
        raise ContractError("restore omits parent lineage")
    return resolved


def verify_or_restore(manifest: RestoreManifest, source: BackupReader, authority: AssetAuthority, *,
                      stage: ObjectStore | None = None, max_staging_bytes: int = DEFAULT_STAGING_BYTES,
                      observed_at: datetime | None = None) -> RestoreReceipt:
    """Verify all originals before importing to private staging. This operation publishes no catalogue state."""
    positive(max_staging_bytes,"restore staging budget")
    if observed_at is not None:
        require_instant(observed_at)
    verified = staged = total = 0
    purpose = "restore" if stage is not None else "verify_backup"

    def report(status,reason):
        return RestoreReceipt(manifest.restore_id,manifest.digest,status,reason,verified,staged,total,
                              observed_at if observed_at is not None else datetime.now(timezone.utc))

    try:
        entries = _authorized_entries(manifest,authority,purpose)
        if sum(asset.object.integrity.bytes for asset in entries.values()) > max_staging_bytes:
            return report("failed","restore_byte_budget")
        with TemporaryDirectory(prefix="vjstv-private-restore-") as temporary:
            group = Path(temporary)
            for index,asset in enumerate(entries.values()):
                if authority.resolve(asset.asset_id,asset.digest,purpose) is None:
                    return report("failed","authorization_denied")
                with source.open(asset.object) as incoming:
                    if stage is None:
                        copy_verified(incoming,asset.object.integrity)
                    else:
                        with (group / str(index)).open("xb") as output:
                            copy_verified(incoming,asset.object.integrity,output)
                verified += 1
                total += asset.object.integrity.bytes
            _authorized_entries(manifest,authority,purpose)
            if stage is not None:
                for index,asset in enumerate(entries.values()):
                    if authority.resolve(asset.asset_id,asset.digest,purpose) is None:
                        return report("failed","authorization_denied")
                    with (group / str(index)).open("rb") as content:
                        stage.put(asset.object,content)
                    staged += 1
                _authorized_entries(manifest,authority,purpose)
    except IntegrityError:
        return report("failed","checksum_or_size_mismatch")
    except PermissionError:
        return report("failed","authorization_denied")
    except FileNotFoundError:
        return report("failed","object_missing")
    except ContractError:
        return report("failed","invalid_lineage")
    except OSError:
        return report("failed","storage_unavailable")
    return report("staged" if stage is not None else "verified","integrity_verified")


def open_restored(manifest: RestoreManifest, receipt: RestoreReceipt, stage: BackupReader,
                  authority: AssetAuthority, asset_id: str, *, max_staging_bytes: int = DEFAULT_STAGING_BYTES) -> BinaryIO:
    """Use a trusted success receipt and reevaluate the current rights of the whole lineage."""
    if (receipt.status != "staged" or receipt.manifest_digest != manifest.digest or receipt.restore_id != manifest.restore_id
            or receipt.verified_count != len(manifest.entries) or receipt.staged_count != len(manifest.entries)):
        raise PermissionError("complete restore receipt required")
    live = _authorized_entries(manifest,authority,"read_restored")
    asset = live.get(asset_id)
    if asset is None:
        raise PermissionError("asset unavailable for restored reads")
    pending = [asset]
    visited = set()
    while pending:
        item = pending.pop()
        if item.asset_id in visited:
            continue
        if item.object.storage_class is StorageClass.QUARANTINE:
            raise PermissionError("quarantined lineage is unavailable for reads")
        visited.add(item.asset_id)
        pending.extend(live[parent.asset_id] for parent in AssetCatalogue.parents(item))
    positive(max_staging_bytes,"restored read staging budget")
    if asset.object.integrity.bytes > max_staging_bytes:
        raise ContractError("restored read exceeds staging budget")
    verified = TemporaryFile()
    try:
        with stage.open(asset.object) as incoming:
            copy_verified(incoming,asset.object.integrity,verified)
        _authorized_entries(manifest,authority,"read_restored")
        verified.seek(0)
        return verified
    except BaseException:
        verified.close()
        raise


@dataclass(frozen=True, slots=True)
class MultipartManifest:
    upload_id: str
    entry: RestoreEntry
    parts: tuple[Integrity, ...]

    def __post_init__(self):
        opaque_id(self.upload_id,"multipart ID")
        if (not isinstance(self.entry,RestoreEntry) or not isinstance(self.parts,tuple) or not 1 <= len(self.parts) <= MAX_PARTS
                or any(not isinstance(part,Integrity) for part in self.parts)):
            raise ContractError("invalid multipart manifest")

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw,Mapping) or raw.keys() != {"schema_version","upload_id","entry","parts"}:
            raise ContractError("invalid multipart fields")
        require_version(raw["schema_version"])
        values = _array(raw["parts"])
        if len(values) > MAX_PARTS:
            raise ContractError("too many upload parts")
        return cls(raw["upload_id"],parse_record(RestoreEntry,raw["entry"]),
                   tuple(parse_record(Integrity,item) for item in values))

    def to_wire(self):
        return {"schema_version":"1","upload_id":self.upload_id,"entry":asdict(self.entry),
                "parts":[asdict(part) for part in self.parts]}

    def _asset(self, authority, *, check_size=True):
        asset = authority.resolve(self.entry.asset_id,self.entry.metadata_digest,"stage_multipart")
        if asset is None:
            raise PermissionError("multipart authorization denied")
        if check_size and sum(part.bytes for part in self.parts) != asset.object.integrity.bytes:
            raise ContractError("multipart byte count differs from asset")
        return asset

    @staticmethod
    def _ref(asset, part):
        return ObjectRef(asset.object.scope,StorageClass.QUARANTINE,part)

    def stage_part(self, index: int, stream: BinaryIO, part_store: ObjectStore, authority: AssetAuthority):
        if type(index) is not int or not 0 <= index < len(self.parts):
            raise ContractError("invalid multipart index")
        asset = self._asset(authority)
        part_store.put(self._ref(asset,self.parts[index]),stream)
        self._asset(authority,check_size=False)

    def missing_parts(self, part_store: BackupReader, authority: AssetAuthority):
        asset = self._asset(authority)
        missing = []
        for index,part in enumerate(self.parts):
            self._asset(authority,check_size=False)
            try:
                with part_store.open(self._ref(asset,part)) as content:
                    copy_verified(content,part)
            except FileNotFoundError:
                missing.append(index)
        self._asset(authority,check_size=False)
        return tuple(missing)

    def finish(self, part_store: BackupReader, target: ObjectStore, authority: AssetAuthority, *,
               max_staging_bytes=DEFAULT_STAGING_BYTES):
        asset = self._asset(authority)
        positive(max_staging_bytes,"multipart staging budget")
        if asset.object.integrity.bytes > max_staging_bytes:
            raise ContractError("multipart staging exceeds byte budget")
        with TemporaryFile() as staging:
            for part in self.parts:
                self._asset(authority, check_size=False)
                with part_store.open(self._ref(asset,part)) as content:
                    copy_verified(content,part,staging)
            self._asset(authority)
            staging.seek(0)
            target.put(asset.object,staging)
            self._asset(authority)
