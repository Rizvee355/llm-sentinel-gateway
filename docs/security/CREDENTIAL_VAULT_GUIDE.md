# Credential Resolution & Encrypted Vault Guide

LLM Sentinel Gateway supports two BYOK credential modes through a single `CredentialResolver` interface (`src/sentinel/core/interfaces/credentials.py`). See [ADR-003](../adr/ADR-003-credential-resolution-and-vault.md).

---

## Mode 1: External Configuration (`SENTINEL_CREDENTIAL_MODE=external`, Default & Recommended)

This is the simplest and lowest-risk mode for most self-hosted deployments. Provider credentials are **never written to SQLite**.

Resolution order for Gemini and OpenRouter:
1. Mounted secret file in `SENTINEL_EXTERNAL_SECRETS_DIR` (e.g., `/run/secrets/gemini_api_key`, `/run/secrets/openrouter_api_key`). Path traversal outside `external_secrets_dir` is blocked.
2. Standard environment variable (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`).

For AWS Bedrock, external mode automatically uses the standard AWS IAM / default credential chain (`AWS_REGION`, IAM role, `AWS_PROFILE`).

---

## Mode 2: Opt-In Encrypted SQLite Vault (`SENTINEL_CREDENTIAL_MODE=vault`)

> **WARNING — Master Key Custody & Loss Consequences (Review Before Activation):**
> - Vault mode encrypts provider credentials using **AES-256-GCM** and stores only `(key_version, nonce_b64, ciphertext_b64)` in SQLite.
> - Master keys are supplied **strictly outside SQLite** via `SENTINEL_VAULT_MASTER_KEYS_JSON`.
> - **There is no recovery backdoor and no plaintext fallback.** If you lose your external master key(s) without an offline backup, every vaulted credential becomes permanently unrecoverable and must be re-entered from your upstream providers.
> - If an attacker obtains both `sentinel.db` and `SENTINEL_VAULT_MASTER_KEYS_JSON`, they can decrypt stored provider keys. Keep backups of the master key in a separate password manager or secrets store from database backups.

### 1. Generate a 256-bit Master Key
```bash
uv run python -c "from sentinel.infrastructure.encryption.aes_gcm import generate_master_key_b64; print(generate_master_key_b64())"
```

### 2. Enable Vault Mode in `.env` (never commit `.env`)
```env
SENTINEL_CREDENTIAL_MODE=vault
SENTINEL_VAULT_ACTIVE_KEY_VERSION=v1
SENTINEL_VAULT_MASTER_KEYS_JSON={"v1":"<paste-generated-base64-32-byte-key>"}
```

If `SENTINEL_VAULT_MASTER_KEYS_JSON` is missing, malformed, has a non-32-byte key, or does not contain `SENTINEL_VAULT_ACTIVE_KEY_VERSION`, startup fails closed immediately.

### 3. Store a Provider Credential via Admin API
```bash
curl -s -X POST http://127.0.0.1:8000/v1/admin/credentials \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"provider": "gemini", "label": "default", "api_key": "<your-gemini-key>"}'
```

The response returns only metadata (`id`, `provider`, `label`, `key_version`, timestamps) — never the secret. Each row binds Additional Authenticated Data (`sentinel:provider_credential:<provider>:<label>`) to prevent cross-row ciphertext substitution attacks.

### 4. Rotating Vault Master Keys (`v1` → `v2`)
1. Generate a new 256-bit key for `v2`.
2. Update `SENTINEL_VAULT_MASTER_KEYS_JSON` to include **both** `v1` and `v2`, and set `SENTINEL_VAULT_ACTIVE_KEY_VERSION=v2`.
3. Restart the gateway.
4. Trigger atomic re-encryption of all stored credentials:
   ```bash
   curl -s -X POST http://127.0.0.1:8000/v1/admin/credentials/rotate \
     -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{"target_key_version": "v2"}'
   ```
5. Verify `/v1/admin/credentials` shows all rows on `key_version: "v2"`.
6. Remove `v1` from `SENTINEL_VAULT_MASTER_KEYS_JSON` and restart.
