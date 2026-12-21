# Maintainer Critical-Path Walkthrough & Audit Notes

This concise guide supports maintainer code review and ownership verification across the five highest-risk code paths in LLM Sentinel Gateway.

---

## 1. Request Lifecycle (`src/sentinel/api/routes/inference.py` → `src/sentinel/modules/routing/orchestrator.py`)
- `RequestContextMiddleware` binds `X-Request-ID` to `structlog.contextvars` and enforces `max_request_body_bytes` before JSON decoding.
- `require_client_scope("inference:chat")` validates the hashed `sgw_` key and binds non-secret `api_key_id`/`user_id` context.
- `GatewayOrchestrator.execute_chat_completion()` (sync) and `prepare_chat_stream()` (SSE) acquire a `ConcurrencyLease` first and guarantee release in `finally`.
- For streaming, `prepare_chat_stream()` probes the first chunk before FastAPI sends HTTP `200 text/event-stream`, so budget denials (`402`), auth errors (`502`), and pre-stream fallbacks work cleanly before headers flush.

## 2. Credential Resolver & Vault (`src/sentinel/modules/credentials/` & `src/sentinel/infrastructure/encryption/aes_gcm.py`)
- Both `ExternalCredentialResolver` and `VaultCredentialResolver` implement `CredentialResolver.resolve(provider, label) -> ResolvedCredential`.
- `ResolvedCredential` hides `api_key` and AWS secret fields from `__repr__` and `__str__`.
- `AesGcmVaultCipher` uses 96-bit CSPRNG nonces and binds AAD to `sentinel:provider_credential:{provider}:{label}`. Swapping ciphertext between rows fails GCM tag verification.

## 3. Provider Adapter Contract (`src/sentinel/core/interfaces/providers.py` & `src/sentinel/modules/providers/`)
- Every adapter validates endpoints (`validate_provider_url` with `follow_redirects=False` or AWS region regex) and model identifiers before making network calls.
- Timeout classification explicitly separates `ConnectTimeout`/`ConnectError` (`dispatch_confirmed=False`, safe to release reservation) from `ReadTimeout`/`RemoteProtocolError` (`dispatch_confirmed=True`, conservative hold).
- `normalize_usage()` returns `TokenUsage(prompt_tokens=None, completion_tokens=None)` whenever provider metadata is missing or invalid — never `0`.

## 4. Budget Reservation & Settlement (`src/sentinel/modules/budgets/service.py`)
- `BudgetService.reserve()` opens a `DatabaseManager.immediate_transaction()` (`BEGIN IMMEDIATE`), checks `idempotency_key`, sums `effective_charged_micro_usd` across every active `global`, `user`, and `api_key` budget in its IANA timezone window, and commits the reservation **before** returning.
- `BudgetService.release()` refuses to refund if `dispatch_confirmed=True` and automatically converts to `unknown_outcome`.
- Any `OperationalError` / `SQLAlchemyError` fails closed as `BudgetVerificationError` (`503`).

## 5. Deterministic Routing & Policy-Preserving Fallback (`src/sentinel/modules/routing/orchestrator.py`)
- Fallback only triggers when `plan.allow_fallback` is `True`, `err.fallback_eligible` is `True` (strictly `429`, `503`, transient `5xx`, or pre-dispatch connect timeout), and remaining wall-clock deadline allows.
- On every fallback target, the orchestrator re-checks `principal.allowed_models`, model capabilities, active pricing, the `allow_cost_increase_on_fallback` guard (default `False`), and a fresh atomic budget reservation.

---

## Suggested Maintainer Mutation Challenges (Verify Tests Catch Regressions)

1. Temporarily change `BEGIN IMMEDIATE` to `BEGIN` in `src/sentinel/infrastructure/database/engine.py` and run `uv run pytest tests/integration/test_budgets_concurrency.py -v` — observe concurrency lock-upgrade failures.
2. Temporarily set `fallback_eligible=True` on `BudgetExceededError` in `src/sentinel/core/exceptions.py` and run `tests/e2e/test_routing_and_inference.py` — confirm the budget-denial no-fallback test catches it.
3. Temporarily remove `aad` binding in `src/sentinel/modules/credentials/vault.py` and run `tests/security/test_hardening_adversarial.py` — confirm the cross-row ciphertext substitution test fails.
