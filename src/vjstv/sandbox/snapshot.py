"""Capture approved UTF-8 bytes from an operator-owned source export."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

from vjstv.contracts import ContractError

MAX_FILES = 64
MAX_FILE_BYTES = 64 * 1024
MAX_SNAPSHOT_BYTES = 256 * 1024
_COMPONENT = re.compile(r"[A-Za-z0-9.][A-Za-z0-9._-]{0,95}")
_EXCLUDED = {".", "..", ".git", ".aws", ".ssh", ".gnupg", ".env", "private", "secrets", "credentials"}


def require_path(path: str) -> None:
    if (not isinstance(path, str) or not 1 <= len(path) <= 256
            or any(not _COMPONENT.fullmatch(part) or part.casefold() in _EXCLUDED
                   or part.casefold().startswith(".env.") for part in path.split("/"))):
        raise ContractError("invalid source path")


def require_sha256(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ContractError("invalid source digest")


def source_text(data: bytes, limit: int = MAX_FILE_BYTES) -> str:
    if type(data) is not bytes or len(data) > limit:
        raise ContractError("source byte limit exceeded")
    try:
        content = data.decode("utf-8")
    except UnicodeError:
        raise ContractError("source must be UTF-8") from None
    if any(ord(char) < 32 and char not in "\r\n\t" for char in content):
        raise ContractError("source contains an unsupported control character")
    return content


@dataclass(frozen=True, slots=True)
class SourceFile:
    path: str
    data: bytes = field(repr=False)
    sha256: str = field(init=False)

    def __post_init__(self) -> None:
        require_path(self.path)
        source_text(self.data)
        object.__setattr__(self, "sha256", sha256(self.data).hexdigest())


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    source_sha: str
    files: tuple[SourceFile, ...]
    sha256: str = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.source_sha, str) or not re.fullmatch(r"[a-f0-9]{40}", self.source_sha):
            raise ContractError("a full source commit SHA is required")
        if (not isinstance(self.files, tuple) or not 1 <= len(self.files) <= MAX_FILES
                or not all(isinstance(item, SourceFile) for item in self.files)):
            raise ContractError("invalid source snapshot files")
        files = tuple(sorted(self.files, key=lambda item: item.path))
        paths = {item.path for item in files}
        overlapping = any(str(parent) in paths for path in paths for parent in PurePosixPath(path).parents)
        if (len(paths) != len(files) or overlapping
                or sum(len(item.data) for item in files) > MAX_SNAPSHOT_BYTES):
            raise ContractError("inconsistent source paths or snapshot byte limit exceeded")
        manifest = json.dumps([self.source_sha, [(item.path, item.sha256) for item in files]], separators=(",", ":"))
        object.__setattr__(self, "files", files)
        object.__setattr__(self, "sha256", sha256(manifest.encode()).hexdigest())

    @classmethod
    def capture(cls, root: Path, source_sha: str, approved_files: Mapping[str, str]) -> SourceSnapshot:
        """Use operator-approved byte digests from the sanitized, pinned export."""
        if not isinstance(approved_files, Mapping) or not 1 <= len(approved_files) <= MAX_FILES:
            raise ContractError("invalid approved source manifest")
        pinned = tuple(approved_files.items())
        if not 1 <= len(pinned) <= MAX_FILES:
            raise ContractError("invalid approved source manifest")
        for path, digest in pinned:
            require_path(path)
            require_sha256(digest)
        files = []
        total = 0
        with ExitStack() as stack:
            try:
                root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, root_fd)
                for path, digest in sorted(pinned):
                    item = SourceFile(path, _read_file(root_fd, path))
                    if item.sha256 != digest:
                        raise ContractError("source file differs from its approved digest")
                    total += len(item.data)
                    if total > MAX_SNAPSHOT_BYTES:
                        raise ContractError("snapshot byte limit exceeded")
                    files.append(item)
            except OSError:
                raise ContractError("approved source file unavailable or unsafe") from None
        return cls(source_sha, tuple(files))

    def file(self, path: str) -> SourceFile | None:
        require_path(path)
        return next((item for item in self.files if item.path == path), None)


def _read_file(root_fd: int, path: str) -> bytes:
    require_path(path)
    parts = path.split("/")
    with ExitStack() as stack:
        directory = root_fd
        for component in parts[:-1]:
            directory = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES:
            raise ContractError("approved source must be a bounded, single-linked regular file")
        stream = stack.enter_context(os.fdopen(fd, "rb", closefd=False))
        return stream.read(MAX_FILE_BYTES + 1)
