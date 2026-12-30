"""Streaming, scoped immutable objects and approved provider backup reads."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import stat
from typing import BinaryIO, Protocol
from uuid import uuid4

from .contracts import ContractError, opaque_id
from .media_assets import Integrity, ObjectRef
from .rights import require_instant

CHUNK_BYTES = 1024**2


class IntegrityError(ValueError):
    """The object does not match the reviewed byte count and checksum."""


class BackupReader(Protocol):
    def open(self, ref: ObjectRef) -> BinaryIO: ...


class ObjectStore(BackupReader, Protocol):
    def put(self, ref: ObjectRef, source: BinaryIO) -> None:
        """Check every byte and commit one immutable object atomically, or raise."""
        ...


def copy_verified(source: BinaryIO, expected: Integrity, target: BinaryIO | None = None):
    """Check exact EOF while bounding memory and bytes read from the adapter."""
    digest = sha256()
    count = 0
    while True:
        chunk = source.read(min(CHUNK_BYTES, expected.bytes - count + 1))
        if type(chunk) is not bytes:
            raise IntegrityError("object reader must provide bytes")
        if not chunk:
            break
        count += len(chunk)
        if count > expected.bytes:
            raise IntegrityError("object exceeds expected size")
        digest.update(chunk)
        if target is not None and target.write(chunk) != len(chunk):
            raise OSError("short stage write")
    if count != expected.bytes or digest.hexdigest() != expected.sha256:
        raise IntegrityError("object checksum or byte count mismatch")


class LocalObjectStore:
    """Content-addressed POSIX storage under a dedicated owner-only directory."""

    def __init__(self, root: Path):
        self.root = root.absolute()
        with self._directory((),create=False):
            pass

    @contextmanager
    def _directory(self, components, *, create):
        with ExitStack() as stack:
            flag = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            current = os.open(self.root,flag)
            stack.callback(os.close,current)
            self._private(current)
            for name in components:
                if create:
                    try:
                        os.mkdir(name,mode=0o700,dir_fd=current)
                        os.fsync(current)
                    except FileExistsError:
                        pass
                current = os.open(name,flag,dir_fd=current)
                stack.callback(os.close,current)
                self._private(current)
            yield current

    @staticmethod
    def _private(directory):
        item = os.fstat(directory)
        if item.st_uid != os.getuid() or item.st_mode & 0o077:
            raise PermissionError("object directory must be owner-only")

    @staticmethod
    def _path(ref):
        if not isinstance(ref,ObjectRef):
            raise ContractError("object reference required")
        return (ref.scope.partition,ref.storage_class.value,ref.integrity.sha256[:2]),ref.integrity.sha256

    @staticmethod
    def _reader(directory,name):
        fd = os.open(name,os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW,dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise PermissionError("object must be an owner-only regular file")
            return os.fdopen(fd,"rb")
        except BaseException:
            os.close(fd)
            raise

    def open(self, ref: ObjectRef) -> BinaryIO:
        directories,name = self._path(ref)
        with self._directory(directories,create=False) as directory:
            return self._reader(directory,name)

    def put(self, ref: ObjectRef, source: BinaryIO) -> None:
        directories,name = self._path(ref)
        with self._directory(directories,create=True) as directory:
            staging = "." + uuid4().hex + ".stage"
            fd = os.open(staging,os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,0o600,dir_fd=directory)
            try:
                with os.fdopen(fd,"wb") as target:
                    copy_verified(source,ref.integrity,target)
                    target.flush()
                    os.fsync(target.fileno())
                try:
                    os.link(staging,name,src_dir_fd=directory,dst_dir_fd=directory,follow_symlinks=False)
                except FileExistsError:
                    # Confirm an existing content address rather than overwriting it.
                    with self._reader(directory,name) as existing:
                        copy_verified(existing,ref.integrity)
                os.fsync(directory)
            finally:
                os.unlink(staging,dir_fd=directory)


@dataclass(frozen=True, slots=True)
class ProviderVersion:
    provider_id: str
    private_object_id: str = field(repr=False)
    version_id: str = field(repr=False)
    expires_at: datetime | None = None

    def __post_init__(self):
        for value in (self.provider_id,self.private_object_id,self.version_id):
            if "://" in opaque_id(value,"provider object version"):
                raise ContractError("provider locators are opaque and revision pinned")
        if self.expires_at is not None:
            require_instant(self.expires_at)


class ApprovedBackupReader:
    """Connect a caller-owned read-only client to an explicitly approved version registry."""

    def __init__(self, versions: Mapping[ObjectRef,ProviderVersion], *,
                 allowed: Callable[[ObjectRef,ProviderVersion],bool], open_version: Callable[[ProviderVersion],BinaryIO],
                 now: Callable[[],datetime] = lambda: datetime.now(timezone.utc)):
        self._versions = dict(versions)
        if any(not isinstance(ref,ObjectRef) or not isinstance(version,ProviderVersion) for ref,version in self._versions.items()):
            raise ContractError("invalid backup provider registry")
        self._allowed = allowed
        self._open_version = open_version
        self._now = now

    def open(self, ref: ObjectRef) -> BinaryIO:
        version = self._versions.get(ref)
        if version is None:
            raise FileNotFoundError("no pinned backup version")
        if version.expires_at is not None:
            now = self._now()
            require_instant(now)
            if now >= version.expires_at:
                raise PermissionError("pinned backup access expired")
        if self._allowed(ref,version) is not True:
            raise PermissionError("backup version is outside current authorization")
        return self._open_version(version)
