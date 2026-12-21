"""AES-256-GCM authenticated encryption engine for opt-in credential vault mode.

Security invariants:
- Master keys must be exactly 256 bits (32 bytes), supplied outside SQLite.
- Each encryption generates a fresh 96-bit (12-byte) CSPRNG nonce via ``secrets.token_bytes``.
- Additional Authenticated Data (AAD) binds ciphertext to its provider/label context so
  swapping ciphertext rows across providers fails authentication.
- Key versioning allows non-destructive key rotation; missing keys or tampered tags fail
  closed with ``VaultError`` and never expose raw key material or plaintext.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from sentinel.core.exceptions import VaultError

AES_256_KEY_BYTES = 32
GCM_NONCE_BYTES = 12


@dataclass(frozen=True, slots=True)
class EncryptedPayload:
    """Versioned authenticated ciphertext envelope stored in SQLite."""

    key_version: str
    nonce_b64: str
    ciphertext_b64: str


class KeyRing:
    """In-memory versioned 256-bit key ring loaded exclusively from external config."""

    def __init__(self, keys: dict[str, bytes], *, active_version: str) -> None:
        if not keys:
            raise VaultError("Vault key ring cannot be empty")
        if active_version not in keys:
            raise VaultError(f"Active key version '{active_version}' not present in key ring")
        for version, raw_key in keys.items():
            if len(raw_key) != AES_256_KEY_BYTES:
                raise VaultError(
                    f"Master key for version '{version}' must be exactly {AES_256_KEY_BYTES} bytes"
                )
        self._keys = dict(keys)
        self._active_version = active_version

    @property
    def active_version(self) -> str:
        return self._active_version

    @classmethod
    def from_json(cls, keys_json: str, *, active_version: str) -> KeyRing:
        try:
            parsed = json.loads(keys_json)
        except json.JSONDecodeError as exc:
            raise VaultError("Vault master keys configuration is not valid JSON") from exc
        if not isinstance(parsed, dict):
            raise VaultError("Vault master keys configuration must be a JSON object")

        decoded: dict[str, bytes] = {}
        for version, b64_key in parsed.items():
            if not isinstance(version, str) or not isinstance(b64_key, str):
                raise VaultError("Vault master key map must have string version and base64 values")
            try:
                raw = base64.b64decode(b64_key.encode("ascii"), validate=True)
            except (binascii.Error, UnicodeEncodeError) as exc:
                raise VaultError(
                    f"Vault master key for version '{version}' is not valid base64"
                ) from exc
            decoded[version] = raw
        return cls(decoded, active_version=active_version)

    def get_key(self, version: str) -> bytes:
        key = self._keys.get(version)
        if key is None:
            raise VaultError(f"Vault master key version '{version}' is not available")
        return key

    def __repr__(self) -> str:
        return (
            f"KeyRing(active_version={self._active_version!r}, "
            f"versions={sorted(self._keys.keys())!r})"
        )


class AesGcmVaultCipher:
    """AES-256-GCM authenticated cipher with versioned keys and AAD binding."""

    def __init__(self, key_ring: KeyRing) -> None:
        self._key_ring = key_ring

    @property
    def active_key_version(self) -> str:
        return self._key_ring.active_version

    def encrypt(
        self,
        plaintext: bytes,
        *,
        aad: bytes,
        key_version: str | None = None,
    ) -> EncryptedPayload:
        version = key_version or self._key_ring.active_version
        key = self._key_ring.get_key(version)
        nonce = secrets.token_bytes(GCM_NONCE_BYTES)
        aesgcm = AESGCM(key)
        ciphertext = aesgcm.encrypt(nonce, plaintext, aad)
        return EncryptedPayload(
            key_version=version,
            nonce_b64=base64.b64encode(nonce).decode("ascii"),
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
        )

    def decrypt(self, payload: EncryptedPayload, *, aad: bytes) -> bytes:
        key = self._key_ring.get_key(payload.key_version)
        try:
            nonce = base64.b64decode(payload.nonce_b64.encode("ascii"), validate=True)
            ciphertext = base64.b64decode(payload.ciphertext_b64.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise VaultError("Stored vault credential envelope is corrupted") from exc

        if len(nonce) != GCM_NONCE_BYTES:
            raise VaultError("Stored vault credential nonce length is invalid")

        aesgcm = AESGCM(key)
        try:
            return aesgcm.decrypt(nonce, ciphertext, aad)
        except InvalidTag as exc:
            raise VaultError(
                "Vault credential integrity verification failed (wrong master key or tampered data)"
            ) from exc

    def rotate(
        self,
        payload: EncryptedPayload,
        *,
        aad: bytes,
        target_key_version: str | None = None,
    ) -> EncryptedPayload:
        """Decrypt under existing version and re-encrypt under the target active version."""
        target = target_key_version or self._key_ring.active_version
        plaintext = self.decrypt(payload, aad=aad)
        return self.encrypt(plaintext, aad=aad, key_version=target)


def generate_master_key_b64() -> str:
    """Generate a cryptographically secure 256-bit master key encoded in base64."""
    return base64.b64encode(secrets.token_bytes(AES_256_KEY_BYTES)).decode("ascii")
