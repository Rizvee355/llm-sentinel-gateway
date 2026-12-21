"""Opt-in AES-256-GCM encrypted SQLite credential vault with key rotation and AAD binding."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select

from sentinel.core.exceptions import ErrorCategory, ProviderError, VaultError
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.models import validate_provider_key
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.database.models import ProviderCredentialModel
from sentinel.infrastructure.encryption.aes_gcm import AesGcmVaultCipher, EncryptedPayload
from sentinel.modules.audit import AuditService


@dataclass(frozen=True, slots=True)
class VaultCredentialMetadata:
    id: str
    provider: str
    label: str
    key_version: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


def _aad_for(provider: str, label: str) -> bytes:
    """Bind ciphertext integrity to provider and label to block cross-row substitution."""
    return f"sentinel:provider_credential:{provider}:{label}".encode()


class VaultCredentialResolver:
    """Encrypted SQLite credential vault using AES-256-GCM.

    Security invariants:
    - Never writes plaintext secrets to SQLite.
    - Never falls back to plaintext if decryption or key lookup fails.
    - Master keys live strictly outside SQLite in external configuration.
    """

    def __init__(
        self,
        db: DatabaseManager,
        cipher: AesGcmVaultCipher,
        audit: AuditService,
    ) -> None:
        self._db = db
        self._cipher = cipher
        self._audit = audit

    def store_credential(
        self,
        *,
        provider: str,
        label: str = "default",
        api_key: str | None = None,
        aws_region: str | None = None,
        aws_access_key_id: str | None = None,
        aws_secret_access_key: str | None = None,
        aws_session_token: str | None = None,
        use_default_aws_chain: bool = False,
        request_id: str | None = None,
    ) -> VaultCredentialMetadata:
        provider_key = validate_provider_key(str(provider))
        secret_payload: dict[str, Any] = {
            "api_key": api_key,
            "aws_region": aws_region,
            "aws_access_key_id": aws_access_key_id,
            "aws_secret_access_key": aws_secret_access_key,
            "aws_session_token": aws_session_token,
            "use_default_aws_chain": use_default_aws_chain,
        }
        plaintext = json.dumps(secret_payload, separators=(",", ":")).encode("utf-8")
        aad = _aad_for(provider_key, label)
        encrypted = self._cipher.encrypt(plaintext, aad=aad)

        with self._db.session() as session:
            existing = session.scalar(
                select(ProviderCredentialModel).where(
                    ProviderCredentialModel.provider == provider_key,
                    ProviderCredentialModel.label == label,
                )
            )
            if existing is None:
                record = ProviderCredentialModel(
                    provider=provider_key,
                    label=label,
                    key_version=encrypted.key_version,
                    nonce_b64=encrypted.nonce_b64,
                    ciphertext_b64=encrypted.ciphertext_b64,
                    is_active=True,
                )
                session.add(record)
                session.flush()
            else:
                record = existing
                record.key_version = encrypted.key_version
                record.nonce_b64 = encrypted.nonce_b64
                record.ciphertext_b64 = encrypted.ciphertext_b64
                record.is_active = True
                session.flush()

            self._audit.record(
                event_type="vault.credential.stored",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="provider_credential",
                resource_id=record.id,
                metadata={
                    "provider": provider_key,
                    "label": label,
                    "key_version": encrypted.key_version,
                },
                session=session,
            )
            return VaultCredentialMetadata(
                id=record.id,
                provider=record.provider,
                label=record.label,
                key_version=record.key_version,
                is_active=record.is_active,
                created_at=record.created_at,
                updated_at=record.updated_at,
            )

    def resolve(
        self,
        provider: str,
        *,
        label: str = "default",
        required: bool = True,
    ) -> ResolvedCredential:
        provider_key = validate_provider_key(str(provider))
        with self._db.session() as session:
            record = session.scalar(
                select(ProviderCredentialModel).where(
                    ProviderCredentialModel.provider == provider_key,
                    ProviderCredentialModel.label == label,
                    ProviderCredentialModel.is_active.is_(True),
                )
            )
            if record is None:
                if not required:
                    return ResolvedCredential(
                        provider=provider_key,
                        source="none",
                        api_key=None,
                    )
                raise ProviderError(
                    f"No active vaulted credential for provider '{provider_key}' (label='{label}')",
                    provider=provider_key,
                    category=ErrorCategory.PROVIDER_AUTH,
                    code="provider_credentials_missing",
                    retryable=False,
                    fallback_eligible=False,
                    dispatch_confirmed=False,
                )

            payload = EncryptedPayload(
                key_version=record.key_version,
                nonce_b64=record.nonce_b64,
                ciphertext_b64=record.ciphertext_b64,
            )
            aad = _aad_for(record.provider, record.label)
            plaintext = self._cipher.decrypt(payload, aad=aad)

        try:
            data = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VaultError("Decrypted vault credential payload is malformed") from exc

        return ResolvedCredential(
            provider=provider_key,
            source="vault",
            api_key=data.get("api_key"),
            aws_region=data.get("aws_region"),
            aws_access_key_id=data.get("aws_access_key_id"),
            aws_secret_access_key=data.get("aws_secret_access_key"),
            aws_session_token=data.get("aws_session_token"),
            use_default_aws_chain=bool(data.get("use_default_aws_chain", False)),
            key_version=record.key_version,
        )

    def rotate_all(
        self,
        *,
        target_key_version: str | None = None,
        request_id: str | None = None,
    ) -> int:
        """Re-encrypt all vaulted credentials under the active (or specified) master key version."""
        target = target_key_version or self._cipher.active_key_version
        rotated_count = 0
        with self._db.immediate_transaction() as session:
            records = session.scalars(select(ProviderCredentialModel)).all()
            for record in records:
                if record.key_version == target:
                    continue
                payload = EncryptedPayload(
                    key_version=record.key_version,
                    nonce_b64=record.nonce_b64,
                    ciphertext_b64=record.ciphertext_b64,
                )
                aad = _aad_for(record.provider, record.label)
                new_payload = self._cipher.rotate(payload, aad=aad, target_key_version=target)
                record.key_version = new_payload.key_version
                record.nonce_b64 = new_payload.nonce_b64
                record.ciphertext_b64 = new_payload.ciphertext_b64
                rotated_count += 1

            self._audit.record(
                event_type="vault.keys.rotated",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                metadata={"target_key_version": target, "rotated_count": rotated_count},
                session=session,
            )
        return rotated_count

    def list_metadata(self) -> list[VaultCredentialMetadata]:
        with self._db.session() as session:
            rows = session.scalars(
                select(ProviderCredentialModel).order_by(ProviderCredentialModel.provider.asc())
            ).all()
            return [
                VaultCredentialMetadata(
                    id=r.id,
                    provider=r.provider,
                    label=r.label,
                    key_version=r.key_version,
                    is_active=r.is_active,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
                for r in rows
            ]
