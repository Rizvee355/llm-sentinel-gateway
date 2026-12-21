"""Security and integration tests for auth, authorization, external resolver, and vault."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from sentinel.config import Settings
from sentinel.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    ProviderError,
    VaultError,
)
from sentinel.core.models import ProviderId
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.encryption.aes_gcm import (
    AesGcmVaultCipher,
    KeyRing,
    generate_master_key_b64,
)
from sentinel.main import create_app
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthService
from sentinel.modules.credentials import ExternalCredentialResolver, VaultCredentialResolver


@pytest.mark.security
def test_api_key_lifecycle_hash_isolation_revocation_and_scopes(tmp_db_url: str) -> None:
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-secret-xyz",  # type: ignore[arg-type]
        api_key_pepper="pepper-secret-xyz",  # type: ignore[arg-type]
    )
    db = DatabaseManager(settings)
    audit = AuditService(db)
    auth = AuthService(db, settings, audit)

    try:
        user = auth.create_user(name="Alice", email="alice@example.com")
        issued = auth.issue_api_key(
            user_id=user.id,
            name="ci-runner",
            scopes=["models:read"],
            allowed_models=["gemini-2.5-flash"],
        )
        assert issued.raw_key.startswith("sgw_")

        # Raw key must NEVER exist in SQLite
        with db.engine.connect() as conn:
            stored_hash = conn.execute(
                text("SELECT key_hash FROM gateway_api_keys WHERE id = :id"),
                {"id": issued.metadata.id},
            ).scalar_one()
            assert issued.raw_key not in stored_hash
            assert stored_hash.startswith("hmac-sha256$v1$")

        # Valid scope succeeds
        principal = auth.authenticate_client_key(issued.raw_key, required_scope="models:read")
        assert principal.api_key_id == issued.metadata.id
        assert principal.is_model_allowed("gemini-2.5-flash") is True
        assert principal.is_model_allowed("openai/gpt-4o") is False

        # Underprivileged scope rejected
        with pytest.raises(AuthorizationError):
            auth.authenticate_client_key(issued.raw_key, required_scope="inference:chat")

        # Tampered key rejected
        with pytest.raises(AuthenticationError):
            auth.authenticate_client_key(
                issued.raw_key[:-1] + ("A" if issued.raw_key[-1] != "A" else "B")
            )

        # Revoked key rejected immediately
        auth.revoke_api_key(issued.metadata.id)
        with pytest.raises(AuthenticationError, match="revoked"):
            auth.authenticate_client_key(issued.raw_key, required_scope="models:read")

        # Expired key rejected
        expired = auth.issue_api_key(
            user_id=user.id,
            name="expired-key",
            expires_at=datetime.now(UTC) - timedelta(seconds=5),
        )
        with pytest.raises(AuthenticationError, match="expired"):
            auth.authenticate_client_key(expired.raw_key)
    finally:
        db.dispose()


@pytest.mark.security
def test_admin_endpoints_reject_client_keys_and_missing_admin_key(client: TestClient) -> None:
    # Missing X-Admin-Key -> 401
    res = client.get("/v1/admin/users")
    assert res.status_code == 401

    # Valid admin key creates user & client key
    admin_headers = {"X-Admin-Key": "test-admin-secret-key-0000"}
    u_res = client.post("/v1/admin/users", json={"name": "Bob"}, headers=admin_headers)
    assert u_res.status_code == 201
    user_id = u_res.json()["id"]

    k_res = client.post(
        "/v1/admin/api-keys",
        json={"user_id": user_id, "name": "client-key"},
        headers=admin_headers,
    )
    assert k_res.status_code == 201
    raw_client_key = k_res.json()["api_key"]

    # Client key MUST NOT grant admin access (neither via Authorization nor via X-Admin-Key)
    assert (
        client.get(
            "/v1/admin/users",
            headers={"Authorization": f"Bearer {raw_client_key}"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/v1/admin/users",
            headers={"X-Admin-Key": raw_client_key},
        ).status_code
        == 401
    )

    # Listing API keys must NEVER expose raw keys or hashes
    list_res = client.get("/v1/admin/api-keys", headers=admin_headers)
    assert list_res.status_code == 200
    assert raw_client_key not in list_res.text
    assert "key_hash" not in list_res.text


@pytest.mark.security
def test_external_credential_resolver_file_env_missing_and_aws_chain(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_db_url: str,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    secrets_dir = tmp_path / "secrets"
    secrets_dir.mkdir()
    (secrets_dir / "gemini_api_key").write_text("fake-gemini-from-file\n", encoding="utf-8")

    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        credential_mode="external",
        external_secrets_dir=secrets_dir,
        bedrock_region="us-west-2",
    )
    resolver = ExternalCredentialResolver(settings)

    # File secret takes precedence and repr never leaks value
    gemini_cred = resolver.resolve(ProviderId.GEMINI)
    assert gemini_cred.source == "external_file"
    assert gemini_cred.api_key == "fake-gemini-from-file"
    assert "fake-gemini-from-file" not in repr(gemini_cred)
    assert "fake-gemini-from-file" not in str(gemini_cred)

    # Missing OpenRouter secret fails cleanly without dispatch
    with pytest.raises(ProviderError) as exc_info:
        resolver.resolve(ProviderId.OPENROUTER)
    assert exc_info.value.dispatch_confirmed is False
    assert exc_info.value.fallback_eligible is False

    # Env var works when set
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-openrouter-env")
    or_cred = resolver.resolve(ProviderId.OPENROUTER)
    assert or_cred.source == "external_env"
    assert or_cred.api_key == "fake-openrouter-env"

    # AWS Bedrock uses default IAM chain without requiring static secrets
    bedrock_cred = resolver.resolve(ProviderId.BEDROCK)
    assert bedrock_cred.use_default_aws_chain is True
    assert bedrock_cred.aws_region == "us-west-2"


@pytest.mark.security
def test_vault_aes_gcm_encryption_tamper_wrong_key_aad_and_rotation(tmp_db_url: str) -> None:
    key_v1 = generate_master_key_b64()
    key_v2 = generate_master_key_b64()
    wrong_key = generate_master_key_b64()

    settings_v1 = Settings(
        env="test",
        database_url=tmp_db_url,
        credential_mode="vault",
        vault_master_keys_json=json.dumps({"v1": key_v1}),  # type: ignore[arg-type]
        vault_active_key_version="v1",
    )
    db = DatabaseManager(settings_v1)
    audit = AuditService(db)
    ring_v1 = KeyRing.from_json(json.dumps({"v1": key_v1}), active_version="v1")
    vault_v1 = VaultCredentialResolver(db=db, cipher=AesGcmVaultCipher(ring_v1), audit=audit)

    try:
        secret_val = "fake-vaulted-gemini-secret-98765"
        meta = vault_v1.store_credential(provider=ProviderId.GEMINI, api_key=secret_val)
        assert meta.key_version == "v1"

        # Plaintext must NEVER appear in SQLite
        with db.engine.connect() as conn:
            row = conn.execute(
                text("SELECT ciphertext_b64, nonce_b64 FROM provider_credentials WHERE id = :id"),
                {"id": meta.id},
            ).one()
            assert secret_val not in row[0]
            assert secret_val not in base64.b64decode(row[0]).decode("latin-1")

        # Normal decrypt works
        resolved = vault_v1.resolve(ProviderId.GEMINI)
        assert resolved.api_key == secret_val
        assert resolved.key_version == "v1"

        # Wrong master key MUST fail closed with VaultError
        wrong_ring = KeyRing.from_json(json.dumps({"v1": wrong_key}), active_version="v1")
        vault_wrong = VaultCredentialResolver(
            db=db, cipher=AesGcmVaultCipher(wrong_ring), audit=audit
        )
        with pytest.raises(VaultError, match="integrity verification failed"):
            vault_wrong.resolve(ProviderId.GEMINI)

        # Rotate v1 -> v2 using multi-version key ring
        ring_v2 = KeyRing.from_json(json.dumps({"v1": key_v1, "v2": key_v2}), active_version="v2")
        vault_v2 = VaultCredentialResolver(db=db, cipher=AesGcmVaultCipher(ring_v2), audit=audit)
        rotated = vault_v2.rotate_all(target_key_version="v2")
        assert rotated == 1

        # After rotation, v2-only key ring decrypts cleanly
        ring_v2_only = KeyRing.from_json(json.dumps({"v2": key_v2}), active_version="v2")
        vault_v2_only = VaultCredentialResolver(
            db=db, cipher=AesGcmVaultCipher(ring_v2_only), audit=audit
        )
        resolved_v2 = vault_v2_only.resolve(ProviderId.GEMINI)
        assert resolved_v2.api_key == secret_val
        assert resolved_v2.key_version == "v2"

        # Tampering ciphertext bit in SQLite MUST fail authentication
        with db.session() as session:
            orig_ct = session.execute(
                text("SELECT ciphertext_b64 FROM provider_credentials WHERE id = :id"),
                {"id": meta.id},
            ).scalar_one()
            raw_ct = bytearray(base64.b64decode(orig_ct))
            raw_ct[0] ^= 0xFF
            tampered_b64 = base64.b64encode(bytes(raw_ct)).decode("ascii")
            session.execute(
                text("UPDATE provider_credentials SET ciphertext_b64 = :ct WHERE id = :id"),
                {"ct": tampered_b64, "id": meta.id},
            )
        with pytest.raises(VaultError, match="integrity verification failed"):
            vault_v2_only.resolve(ProviderId.GEMINI)
    finally:
        db.dispose()


@pytest.mark.e2e
def test_admin_vault_api_never_returns_secrets(tmp_db_url: str) -> None:
    key_v1 = generate_master_key_b64()
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-key-vault-test",  # type: ignore[arg-type]
        credential_mode="vault",
        vault_master_keys_json=json.dumps({"v1": key_v1}),  # type: ignore[arg-type]
        vault_active_key_version="v1",
    )
    with TestClient(create_app(settings)) as vault_client:
        headers = {"X-Admin-Key": "admin-key-vault-test"}
        res = vault_client.post(
            "/v1/admin/credentials",
            json={"provider": "gemini", "api_key": "super-secret-provider-key-xyz"},
            headers=headers,
        )
        assert res.status_code == 201
        assert "super-secret-provider-key-xyz" not in res.text
        assert res.json()["key_version"] == "v1"

        # Listing and audit events must also never contain the secret
        list_res = vault_client.get("/v1/admin/credentials", headers=headers)
        assert list_res.status_code == 200
        assert "super-secret-provider-key-xyz" not in list_res.text

        audit_res = vault_client.get("/v1/admin/audit-events", headers=headers)
        assert audit_res.status_code == 200
        assert "super-secret-provider-key-xyz" not in audit_res.text
