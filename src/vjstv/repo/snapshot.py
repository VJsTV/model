"""Bounded manifest for an operator-reviewed, offline source selection."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from pathlib import PurePosixPath
import re

from ..contracts import require_version

MAX_FILES = 1024
MAX_BLOB = 128 * 1024
MAX_SNAPSHOT = 8 * 1024 * 1024
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}/[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
REVISION = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"[a-f0-9]{64}")
PATH = re.compile(r"[A-Za-z0-9._/-]{1,320}")
LANGUAGES = {
    ".py": "python", ".rb": "ruby", ".js": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".yaml": "yaml", ".yml": "yaml", ".json": "json",
    ".rs": "rust", ".css": "css", ".toml": "toml", ".jsonc": "jsonc",
    ".liquid": "liquid", ".html": "liquid", ".md": "documentation", ".txt": "documentation",
}
_EXCLUDED = {
    "_site", "dist", "build", "vendor", "node_modules", "coverage", "private", "secrets",
    "audit", "audits", "credentials", "research", "logs", "reports", "media", "assets",
}
_SENSITIVE_NAME = re.compile(r"(?:secret|credential|token|password|audit|private)[s]?(?:[._-]|$)")


def require_match(pattern: re.Pattern, value: object, message: str) -> None:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError(message)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_language(path: str) -> str | None:
    """Classify before requesting bytes from the snapshot reader."""
    require_match(PATH, path, "invalid repository path")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid repository path")
    lower = [part.lower() for part in parts]
    suffix = PurePosixPath(path).suffix.lower()
    checked = lower[1:] if lower[0] == "assets" and suffix in {".css", ".js", ".mjs"} else lower
    if any(part in _EXCLUDED or (part.startswith(".") and part != ".github")
           for part in checked) and path != ".replit":
        return None
    if _SENSITIVE_NAME.search(lower[-1]) or lower[-1].endswith((".min.js", ".bundle.js")):
        return None
    if path in {"CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"}:
        return "owners"
    return {"Gemfile": "ruby", ".replit": "toml"}.get(path) or LANGUAGES.get(suffix)


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    path: str
    blob_digest: str
    size: int
    mode: str = "100644"

    def __post_init__(self) -> None:
        source_language(self.path)
        require_match(DIGEST, self.blob_digest, "invalid source digest")
        if type(self.size) is not int or not 0 <= self.size <= 2**53 - 1:
            raise ValueError("invalid source size")
        if self.mode not in ("100644", "100755", "120000", "160000"):
            raise ValueError("invalid source mode")

    @property
    def language(self) -> str | None:
        if self.mode in ("100644", "100755") and 0 < self.size <= MAX_BLOB:
            return source_language(self.path)
        return None


@dataclass(frozen=True, slots=True)
class RepositorySnapshot:
    repository: str
    revision: str
    files: tuple[ManifestEntry, ...]

    def __post_init__(self) -> None:
        require_match(REPOSITORY, self.repository, "invalid repository name")
        require_match(REVISION, self.revision, "full commit SHA required")
        if (not isinstance(self.files, tuple) or len(self.files) > MAX_FILES
                or any(not isinstance(entry, ManifestEntry) for entry in self.files)):
            raise ValueError("invalid source manifest")
        if len({entry.path for entry in self.files}) != len(self.files):
            raise ValueError("duplicate source path")
        if sum(entry.size for entry in self.files if entry.language) > MAX_SNAPSHOT:
            raise ValueError("source selection exceeds byte limit")

    @classmethod
    def parse(cls, raw: Mapping) -> RepositorySnapshot:
        if not isinstance(raw, Mapping) or raw.keys() != {"schema_version", "repository", "revision", "files"}:
            raise ValueError("invalid source manifest fields")
        require_version(raw["schema_version"])
        files = raw["files"]
        if not isinstance(files, list) or len(files) > MAX_FILES:
            raise ValueError("invalid source manifest files")
        if any(not isinstance(entry, Mapping) or entry.keys() != {"path", "blob_digest", "size", "mode"}
               for entry in files):
            raise ValueError("invalid source manifest entry")
        return cls(raw["repository"], raw["revision"], tuple(ManifestEntry(**entry) for entry in files))
