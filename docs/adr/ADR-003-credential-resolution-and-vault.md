# ADR-003: Dual Credential Resolution (External Default + Opt-In AES-256-GCM Vault)

- **Status:** Accepted (Frozen)
- **Date:** 2026-12-21

## Context

LLM Sentinel Gateway operates as a BYOK gateway. Users have different operational preferences: many prefer supplying provider API keys via environment variables, IAM roles, or mounted secret files (Docker secrets / tmpfs), while others want an encrypted local vault stored in SQLite for managing provider credentials dynamically.

## Decision

Implement a single `CredentialResolver` interface supporting two explicit modes configured via `SENTINEL_CREDENTIAL_MODE`:

1. **`external` (Default, Recommended):** Resolves provider credentials from mounted secret files (`SENTINEL_EXTERNAL_SECRETS_DIR`) or process environment variables (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, and the standard AWS IAM/default credential chain for AWS Bedrock). No provider secret material is persisted in SQLite.
2. **`vault` (Opt-In):** Stores provider credentials encrypted in the `provider_credentials` SQLite table using **AES-256-GCM** (authenticated encryption with 96-bit CSPRNG nonces and AAD binding provider ID, credential label, and key version).
   - Master keys are 256-bit keys supplied **exclusively outside SQLite** via `SENTINEL_VAULT_MASTER_KEYS_JSON` (versioned map `{"v1": "<base64>", "v2": "<base64>"}`).
   - Key rotation is supported via `key_version` metadata and an explicit re-encryption operation.
   - **Never downgrades to plaintext:** If vault mode is enabled without valid master keys, startup fails immediately. Tampered ciphertext, mismatched AAD, or unknown key versions raise `VaultError` and fail closed.

Gateway client API keys are never stored in recoverable form; they are stored solely as salted/peppered one-way cryptographic hashes (`HMAC-SHA256` with scrypt/server pepper verification).

## Alternatives Considered

- **Vault-only mode:** Rejected because external env/mounted-secret + AWS IAM role chains are simpler and safer for most self-hosted deployments.
- **External KMS (HashiCorp Vault / AWS KMS) in MVP:** Deferred to future versions to keep single-instance local setup dependency-free.

## Consequences

- Operators must understand key-management responsibility before enabling vault mode: losing the external master key permanently renders vaulted credentials unrecoverable.
- All resolution paths return redacted-safe credential containers and never log or serialize secret values.
