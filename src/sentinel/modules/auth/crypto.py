"""Cryptographic generation and keyed hashing for high-entropy gateway API keys."""

from __future__ import annotations

import hashlib
import hmac
import secrets

KEY_PREFIX_TAG = "sgw_"
KEY_PREFIX_LEN = 12  # e.g. "sgw_" + 8 chars (non-secret lookup prefix)
HASH_SCHEME = "hmac-sha256$v1$"
_DEFAULT_DOMAIN_KEY = b"sentinel-gateway-api-key-hash-v1"


def generate_api_key() -> tuple[str, str]:
    """Generate a high-entropy (256-bit) gateway API key and its non-secret lookup prefix."""
    token = secrets.token_urlsafe(32)
    raw_key = f"{KEY_PREFIX_TAG}{token}"
    prefix = raw_key[:KEY_PREFIX_LEN]
    return raw_key, prefix


def hash_api_key(raw_key: str, *, pepper: str | None) -> str:
    """Compute a one-way keyed HMAC-SHA256 hash of a high-entropy gateway API key."""
    key_material = pepper.encode("utf-8") if pepper else _DEFAULT_DOMAIN_KEY
    digest = hmac.new(key_material, raw_key.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{HASH_SCHEME}{digest}"


def verify_api_key(raw_key: str, stored_hash: str, *, pepper: str | None) -> bool:
    """Verify a raw gateway API key against its stored hash in constant time."""
    if not raw_key or not stored_hash.startswith(HASH_SCHEME):
        return False
    expected = hash_api_key(raw_key, pepper=pepper)
    return hmac.compare_digest(expected, stored_hash)


def extract_key_prefix(raw_key: str) -> str | None:
    """Extract the non-secret prefix if the key matches the gateway key format."""
    if not raw_key.startswith(KEY_PREFIX_TAG) or len(raw_key) < KEY_PREFIX_LEN + 8:
        return None
    return raw_key[:KEY_PREFIX_LEN]
