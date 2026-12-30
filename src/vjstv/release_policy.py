"""Offline broadcast manifest contracts and delegated signature verification."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from typing import Protocol

from .broadcast_security import require_instant
from .contracts import ContractError, opaque_id

MAX_REVISION = 2**53 - 1
MAX_VALIDITY = timedelta(hours=1)


class SignatureVerifier(Protocol):
    def verify(self, message: bytes, signature: bytes, signer_id: str) -> bool: ...


def require_digest(value: str) -> None:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ContractError("expected lowercase sha256 digest")


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class ReleaseManifest:
    revision: int
    channel: str
    image_digest: str
    playlist_digest: str
    grant_revision: str
    signer_id: str
    expires_at: datetime

    def __post_init__(self) -> None:
        if type(self.revision) is not int or self.revision < 1:
            raise ContractError("invalid revision")
        opaque_id(self.channel, "channel")
        opaque_id(self.grant_revision, "grant_revision")
        opaque_id(self.signer_id, "signer_id")
        require_digest(self.image_digest)
        require_digest(self.playlist_digest)
        require_instant(self.expires_at)

    def _wire_fields(self) -> dict:
        return {
            "revision": self.revision, "channel": self.channel, "image_digest": self.image_digest,
            "playlist_digest": self.playlist_digest, "grant_revision": self.grant_revision,
            "signer_id": self.signer_id, "expires_at": self.expires_at.isoformat(),
        }

    def bytes_to_sign(self) -> bytes:
        return _canonical(self._wire_fields())


@dataclass(frozen=True, slots=True)
class ReleaseManifestV2(ReleaseManifest):
    host_group: str
    epoch: int
    issued_at: datetime
    rollback_from_revision: int | None = None
    restore_revision: int | None = None

    def __post_init__(self) -> None:
        ReleaseManifest.__post_init__(self)
        opaque_id(self.host_group, "host_group")
        require_instant(self.issued_at)
        if (type(self.epoch) is not int or not 1 <= self.epoch <= MAX_REVISION
                or self.revision > MAX_REVISION or not timedelta(0) < self.expires_at - self.issued_at <= MAX_VALIDITY):
            raise ContractError("invalid release epoch, revision or validity interval")
        if self.rollback_from_revision is not None or self.restore_revision is not None:
            if (type(self.rollback_from_revision) is not int or type(self.restore_revision) is not int
                    or not 1 <= self.restore_revision < self.rollback_from_revision < self.revision):
                raise ContractError("invalid rollback revision references")

    def _wire_fields(self) -> dict:
        fields = ReleaseManifest._wire_fields(self)
        return {**fields, "schema_version": "2", "host_group": self.host_group, "epoch": self.epoch,
                "issued_at": _timestamp(self.issued_at), "expires_at": _timestamp(self.expires_at),
                "rollback_from_revision": self.rollback_from_revision, "restore_revision": self.restore_revision}

    @classmethod
    def parse(cls, payload: bytes) -> ReleaseManifestV2:
        if not isinstance(payload, bytes) or not 1 <= len(payload) <= 8192:
            raise ContractError("invalid manifest size")
        try:
            raw = json.loads(payload.decode("utf-8"))
            if not isinstance(raw, dict) or raw.pop("schema_version", None) != "2":
                raise ContractError("invalid manifest version")
            raw["issued_at"] = datetime.fromisoformat(raw["issued_at"])
            raw["expires_at"] = datetime.fromisoformat(raw["expires_at"])
            candidate = cls(**raw)
            canonical = candidate.bytes_to_sign()
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            raise ContractError("invalid release manifest") from None
        # Comparing the encoded form also rejects duplicate fields and alternate encodings.
        if canonical != payload:
            raise ContractError("manifest is not canonical")
        return candidate


@dataclass(frozen=True, slots=True)
class ReleaseDecision:
    allowed: bool
    reason: str


def signature_valid(manifest: ReleaseManifest, signature: bytes, verifier: SignatureVerifier | None) -> bool:
    if verifier is None or not isinstance(signature, bytes) or not signature:
        return False
    try:
        return verifier.verify(manifest.bytes_to_sign(), signature, manifest.signer_id) is True
    except Exception:
        return False


def authorize_release(manifest: ReleaseManifest, signature: bytes, verifier: SignatureVerifier | None,
                      approved_signer: str, last_revision: int, expected_channel: str,
                      approved_grant_revision: str, now: datetime) -> ReleaseDecision:
    """Legacy v1 policy check with a caller-provided cutoff. The release gate owns persistent state."""
    require_instant(now)
    if type(last_revision) is not int or last_revision < 0:
        raise ContractError("invalid revision floor")
    if manifest.channel != expected_channel:
        return ReleaseDecision(False, "wrong channel")
    if manifest.revision <= last_revision:
        return ReleaseDecision(False, "replay or rollback revision")
    if manifest.expires_at <= now:
        return ReleaseDecision(False, "expired release")
    if manifest.grant_revision != approved_grant_revision:
        return ReleaseDecision(False, "rights grant not current")
    if manifest.signer_id != approved_signer:
        return ReleaseDecision(False, "unauthorized signer")
    if verifier is None or not isinstance(signature, bytes) or not signature:
        return ReleaseDecision(False, "missing cryptographic verification")
    if not signature_valid(manifest, signature, verifier):
        return ReleaseDecision(False, "invalid signature")
    return ReleaseDecision(True, "policy and external signature verifier accepted")
