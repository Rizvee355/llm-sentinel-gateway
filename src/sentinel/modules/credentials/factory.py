"""Factory constructing the configured CredentialResolver without silent downgrade."""

from __future__ import annotations

from sentinel.config import Settings
from sentinel.core.exceptions import VaultError
from sentinel.core.interfaces.credentials import CredentialResolver
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.encryption.aes_gcm import AesGcmVaultCipher, KeyRing
from sentinel.modules.audit import AuditService
from sentinel.modules.credentials.external import ExternalCredentialResolver
from sentinel.modules.credentials.vault import VaultCredentialResolver


def build_credential_resolver(
    settings: Settings,
    db: DatabaseManager,
    audit: AuditService,
) -> CredentialResolver:
    """Construct either ExternalCredentialResolver (default) or VaultCredentialResolver (opt-in)."""
    if settings.credential_mode == "external":
        return ExternalCredentialResolver(settings)

    if settings.vault_master_keys_json is None:
        raise VaultError(
            "Vault mode requires SENTINEL_VAULT_MASTER_KEYS_JSON; plaintext fallback is forbidden."
        )
    key_ring = KeyRing.from_json(
        settings.vault_master_keys_json.get_secret_value(),
        active_version=settings.vault_active_key_version,
    )
    cipher = AesGcmVaultCipher(key_ring)
    return VaultCredentialResolver(db=db, cipher=cipher, audit=audit)
