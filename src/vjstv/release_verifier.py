"""Verify Ed25519 signatures with an owner-selected local OpenSSL 3 executable."""
from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from .contracts import ContractError, opaque_id

# DER SubjectPublicKeyInfo header for a 32-byte Ed25519 public key (RFC 8410).
_ED25519_SPKI = bytes.fromhex("302a300506032b6570032100")


class OpenSSLEd25519Verifier:
    def __init__(self, executable: str | Path, public_keys: Mapping[str, bytes]):
        self._executable = Path(executable)
        if not self._executable.is_absolute():
            raise ContractError("an absolute trusted OpenSSL executable is required")
        self._keys = {}
        for signer, public_key in public_keys.items():
            opaque_id(signer, "signer_id")
            if type(public_key) is not bytes or len(public_key) != 32:
                raise ContractError("expected an Ed25519 public key")
            self._keys[signer] = _ED25519_SPKI + public_key

    def verify(self, message: bytes, signature: bytes, signer_id: str) -> bool:
        if (not isinstance(signer_id, str) or not isinstance(signature, bytes) or len(signature) != 64
                or not isinstance(message, bytes) or not 1 <= len(message) <= 8192):
            return False
        key = self._keys.get(signer_id)
        if key is None:
            return False
        try:
            with TemporaryDirectory(prefix="vjstv-verify-") as temporary:
                folder = Path(temporary)
                (folder / "public.der").write_bytes(key)
                (folder / "manifest").write_bytes(message)
                (folder / "signature").write_bytes(signature)
                result = subprocess.run(
                    [str(self._executable), "pkeyutl", "-verify", "-rawin", "-pubin",
                     "-keyform", "DER", "-inkey", "public.der", "-in", "manifest", "-sigfile", "signature"],
                    cwd=folder, env={"OPENSSL_CONF": os.devnull}, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, check=False,
                )
                return result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
