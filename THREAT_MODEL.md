# Threat Model — LLM Sentinel Gateway

This document analyzes security assets, trust boundaries, concrete abuse scenarios, implemented mitigations, verification evidence, and residual risks for `v0.1.0`.

## 1. Protected Assets

1. **Provider Credentials:** User-owned Gemini API keys, OpenRouter API keys, and AWS IAM / Bedrock credentials.
2. **Gateway Authentication Material:** Admin API key (`SENTINEL_ADMIN_API_KEY`), client API key hashes & pepper (`SENTINEL_API_KEY_PEPPER`), and vault master keys (`SENTINEL_VAULT_MASTER_KEYS_JSON`).
3. **Budget & Ledger Integrity:** `budgets`, `budget_reservations`, `pricing_versions`, and `usage_records` tables governing spending admission.
4. **Prompt & Response Confidentiality:** User conversation payloads sent to `/v1/chat/completions`.
5. **Gateway Availability:** Protection against oversized payloads, runaway retries, unbounded concurrency, and SSRF pivots.

## 2. Trust Boundaries

- **Boundary A (Client ↔ Public Inference API):** Untrusted or semi-trusted application clients authenticated with scoped `Bearer sgw_...` keys.
- **Boundary B (Operator ↔ Admin API):** Privileged operator channel strictly authenticated with `X-Admin-Key`, separated from client keys.
- **Boundary C (Gateway ↔ Local Persistence & Host):** SQLite database file + host filesystem/environment holding external secrets or vault master keys.
- **Boundary D (Gateway ↔ Upstream Providers):** Outbound HTTPS traffic strictly restricted to allowlisted official provider hostnames (`generativelanguage.googleapis.com`, `openrouter.ai`, official AWS Bedrock regional endpoints).

## 3. Threats, Mitigations, and Verification Evidence

| Threat / Abuse Case | Mitigation Implemented | Automated Verification |
| --- | --- | --- |
| **T1: Stolen, revoked, expired, or underprivileged client key** | 256-bit CSPRNG `sgw_` keys; one-way keyed HMAC-SHA256 hashing with server pepper; constant-time `hmac.compare_digest`; immediate revocation, expiration, and scope enforcement. | `tests/security/test_auth_and_vault.py` |
| **T2: Client key escalating to administrative API** | Admin routes (`/v1/admin/*`) enforce `X-Admin-Key` verified exclusively against `SENTINEL_ADMIN_API_KEY`; client `Bearer` tokens are rejected; admin access fails closed if unconfigured. | `tests/security/test_auth_and_vault.py::test_admin_endpoints_reject_client_keys_and_missing_admin_key` |
| **T3: Secret or prompt leakage in logs, traces, audit trail, or error responses** | Mandatory `structlog` redaction processor scrubs sensitive keys and regex secret patterns (`Bearer`, `sgw_`, `AIza`, `sk-or-`, `AKIA/ASIA`, query params) plus prompt content by default (`SENTINEL_LOG_PROMPT_CONTENT=false`). `ResolvedCredential.__repr__` hides secrets. `safe_span` redacts OTEL attributes. Error handlers redact messages and never expose stack traces or DSNs. | `tests/unit/test_foundation.py`, `tests/security/test_hardening_adversarial.py::test_secrets_and_prompts_redacted_from_logs_traces_and_errors` |
| **T4: SQLite file exposure exposing vaulted provider credentials or tampering ciphertext** | Opt-in vault uses AES-256-GCM with fresh 96-bit CSPRNG nonces; master keys live strictly outside SQLite; AAD binds ciphertext to `(provider, label)` blocking cross-row swaps; wrong key or bit-flip fails closed with `VaultError`; zero plaintext fallback. | `tests/security/test_auth_and_vault.py`, `tests/security/test_hardening_adversarial.py::test_vault_aad_blocks_cross_row_ciphertext_substitution` |
| **T5: SSRF / metadata service (`169.254.169.254`) pivot via provider URLs or redirects** | Fixed HTTPS host allowlists per adapter (`generativelanguage.googleapis.com`, `openrouter.ai`), AWS region regex allowlist for Bedrock, strict model ID regex blocking `../` path traversal, `follow_redirects=False` on all `httpx` clients. | `tests/contract/test_gemini_adapter.py`, `tests/contract/test_openrouter_adapter.py`, `tests/contract/test_bedrock_adapter.py` |
| **T6: Concurrent request burst overspending gateway budget** | Atomic check-and-reserve inside SQLite `BEGIN IMMEDIATE` transaction before provider dispatch; fixed-precision integer micro-USD arithmetic with conservative ceiling rounding; idempotency keys prevent double reservation/settlement. | `tests/integration/test_budgets_concurrency.py::test_concurrent_requests_cannot_overspend_remaining_budget` |
| **T7: Budget or policy bypass via provider fallback or retries** | Budget denial (`402`), auth errors, validation errors, policy denials, and capability errors have `fallback_eligible=False`; API key `allowed_models` and fallback cost-increase guard re-evaluated on every target; retries bounded to `0..3` within a total wall-clock deadline; rate/concurrency lease spans retries. | `tests/e2e/test_routing_and_inference.py`, `tests/security/test_hardening_adversarial.py::test_fallback_cannot_bypass_api_key_allowed_models_policy` |
| **T8: Ambiguous timeouts, missing usage metadata, or stream disconnects draining budget silently** | Post-dispatch timeouts (`ReadTimeout`), missing/malformed usage metadata, and mid-stream client disconnects transition reservations to `unknown_outcome`, retaining `reserved_cost_micro_usd` conservatively rather than releasing to `$0`. Unknown pricing fails closed (`422`). | `tests/integration/test_budgets_concurrency.py`, `tests/integration/test_usage_and_pricing.py`, `tests/e2e/test_streaming_and_observability.py` |
| **T9: Database outage or lock bypassing spending controls** | Any SQLite lock timeout or DB unavailability during budget verification raises `BudgetVerificationError` (`503`) and blocks provider dispatch (fail closed). | `tests/integration/test_budgets_concurrency.py`, `tests/security/test_hardening_adversarial.py::test_database_unavailable_fails_closed_for_readiness_and_billable_requests` |
| **T10: Container privilege escalation or oversized payload DoS** | Non-root container user (`sentinel`, UID 10001), `cap_drop: [ALL]`, `no-new-privileges`, `read_only` rootfs in Compose, `max_request_body_bytes` middleware check (`413`), restrictive default CORS (`[]`). | `Dockerfile`, `docker-compose.yml`, `tests/unit/test_foundation.py` |

## 4. Residual Risks & Operational Limitations

1. **Host Compromise:** Because this is a self-hosted single-node gateway, an attacker with root/process-memory access on the host can read environment variables, mounted secrets, or in-memory vault keys.
2. **Gateway-Side Admission vs Provider Billing:** Gateway budgets cannot prevent an upstream provider from billing more than the pre-dispatch upper-bound estimate if actual input tokenization exceeds the heuristic or if provider pricing changes before the operator updates `pricing_versions`.
3. **Single-Instance Rate Limits:** Rate-limit counters live in process memory and reset on process restart; horizontal scaling requires an approved future ADR (e.g., PostgreSQL + Redis).
4. **TLS Termination:** The gateway serves plain HTTP (`uvicorn`) on `127.0.0.1:8000` by default. Operators exposing it beyond localhost **must** place it behind a TLS-terminating reverse proxy (Nginx, Caddy, Envoy) and restrict `/v1/admin/*` network reachability.
5. **No Formal Security Audit:** Automated tests and `pip-audit` checks reduce defect risk but do not constitute formal penetration testing or security certification.
