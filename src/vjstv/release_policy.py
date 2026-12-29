"""Offline release policy; signature cryptography delegated to reviewed verifier."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from json import dumps
from typing import Protocol
from .contracts import ContractError, opaque_id

class SignatureVerifier(Protocol):
    def verify(self, message: bytes, signature: bytes, signer_id: str) -> bool: ...

@dataclass(frozen=True, slots=True)
class ReleaseManifest:
    revision: int
    channel: str
    image_digest: str
    playlist_digest: str
    grant_revision: str
    signer_id: str
    expires_at: datetime

    def __post_init__(self):
        if type(self.revision) is not int or self.revision<1:
            raise ContractError("invalid revision")
        for val,name in ((self.channel,"channel"),(self.grant_revision,"grant_revision"),(self.signer_id,"signer_id")):
            opaque_id(val,name)
        for value in (self.image_digest,self.playlist_digest):
            if not isinstance(value,str) or len(value)!=64 or any(c not in "0123456789abcdef" for c in value):
                raise ContractError("expected lowercase sha256 digest")
        if self.expires_at.tzinfo is None:
            raise ContractError("expiry must be timezone aware")

    def bytes_to_sign(self)->bytes:
        return dumps({"revision":self.revision,"channel":self.channel,"image_digest":self.image_digest,
                      "playlist_digest":self.playlist_digest,"grant_revision":self.grant_revision,
                      "signer_id":self.signer_id,"expires_at":self.expires_at.isoformat()},sort_keys=True,separators=(",",":")).encode("utf-8")

@dataclass(frozen=True, slots=True)
class ReleaseDecision:
    allowed: bool
    reason: str

def authorize_release(manifest:ReleaseManifest, signature:bytes, verifier:SignatureVerifier|None,
                      approved_signer:str, last_revision:int, expected_channel:str,
                      approved_grant_revision:str, now:datetime)->ReleaseDecision:
    if now.tzinfo is None:
        raise ContractError("clock must be timezone aware")
    if manifest.channel!=expected_channel:
        return ReleaseDecision(False,"wrong channel")
    if manifest.revision<=last_revision:
        return ReleaseDecision(False,"replay or rollback revision")
    if manifest.expires_at<=now:
        return ReleaseDecision(False,"expired release")
    if manifest.grant_revision!=approved_grant_revision:
        return ReleaseDecision(False,"rights grant not current")
    if manifest.signer_id!=approved_signer:
        return ReleaseDecision(False,"unauthorized signer")
    if verifier is None or not isinstance(signature,bytes) or not signature:
        return ReleaseDecision(False,"missing cryptographic verification")
    if not verifier.verify(manifest.bytes_to_sign(),signature,manifest.signer_id):
        return ReleaseDecision(False,"invalid signature")
    return ReleaseDecision(True,"policy and external signature verifier accepted")
