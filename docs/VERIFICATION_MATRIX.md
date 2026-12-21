# Terminal Verification Matrix — LLM Sentinel Gateway

This verification matrix records actual terminal-executed verification across all 11 original roadmap stages plus the provider expansion (OpenAI, Anthropic, Custom OpenAI-Compatible), Docker deployment, and CI quality gates.

**Verification Date:** 2026-12-21  
**Environment:** Ubuntu 24.04 Linux, Python 3.12.16, `uv`, SQLite (WAL mode), Docker 29.10.0  
**Honesty Notice:** All provider tests below were verified using deterministic contract doubles and real local TCP HTTP mock servers (`ThreadingHTTPServer` + real `httpx` sockets), plus a live-process Uvicorn HTTP test harness. Paid live cloud provider API calls remain opt-in (`@pytest.mark.live`, `SENTINEL_RUN_LIVE_TESTS=1`) and were **not** executed without explicit authorization.

---

## Verification Summary (13 Required Areas)

| # | Area | Exact Terminal Command(s) Executed | Expected Result | Actual Result & Evidence | Status |
|---|---|---|---|---|---|
| 1 | **Repository & Environment** | `git status -sb`, `uv lock --check`, `uv run python -c "...Settings()..."` | Clean repo, consistent `uv.lock`, non-SQLite URL and unsafe vault mode rejected | `## main`, `Resolved 82 packages in 3ms`, `Non-SQLite rejected: OK`, `Vault without master key rejected: OK`, `allow_local_http_providers is False` | **PASS** |
| 2 | **Database & Migrations** | `alembic upgrade 0005_routing_policies && alembic upgrade head && alembic downgrade base && alembic upgrade head` + SQLite PRAGMA & FK probe | Clean upgrade `0001`→`0005`→`0006`, reversible downgrade→upgrade, `foreign_keys=1`, `journal_mode=wal`, `busy_timeout=5000`, 11 tables, FK rejection | Reached `0006_custom_providers (head)`, 11 tables verified (`alembic_version`, `audit_events`, `budget_reservations`, `budgets`, `custom_providers`, `gateway_api_keys`, `gateway_users`, `pricing_versions`, `provider_credentials`, `routing_policies`, `usage_records`), `foreign_keys=1`, `journal_mode=wal`, `busy_timeout=5000`, invalid FK raised `IntegrityError` | **PASS** |
| 3 | **Authentication & Admin Isolation** | `uv run pytest tests/security/test_auth_and_vault.py -v` + `uv run python scripts/verify_e2e_terminal.py` | Key issuance/prefix/HMAC-SHA256 hash, invalid/revoked/expired rejection, scope & model allowlist enforcement, strict `X-Admin-Key` isolation | All 5 tests in `test_auth_and_vault.py` PASSED; live Uvicorn process returned `401` on invalid & revoked keys and `200` on valid key | **PASS** |
| 4 | **Credentials & Vault** | `uv run pytest tests/security/test_auth_and_vault.py tests/security/test_hardening_adversarial.py tests/e2e/test_provider_expansion_e2e.py -v` | External env/secret-file/AWS chain, AES-256-GCM encrypt/decrypt, wrong-key/tamper/cross-row AAD rejection, key rotation, custom provider vault keys, zero secret leakage | All auth/vault/adversarial tests PASSED; cross-row AAD substitution raised `VaultError`, vault-encrypted custom provider key resolved dynamically without plaintext in `custom_providers` table, `sk-proj-...` and `sk-ant-...` scrubbed from logs | **PASS** |
| 5 | **All Six Provider Integrations** | `uv run pytest tests/contract/ -m "not live" -v` + `uv run python scripts/verify_e2e_terminal.py` | Gemini, OpenRouter, Bedrock, OpenAI, Anthropic, Custom OpenAI-compatible: registration, credentials, translation, real HTTP transport, streaming, errors, timeouts, capabilities, SSRF | 23 contract tests PASSED (5 opt-in live tests deselected); live E2E script verified sync + streaming over real TCP HTTP sockets for Gemini (45 tok), OpenRouter (150 tok), OpenAI (150 tok), Anthropic (70 tok w/ cache fields), Custom (150 tok), and deterministic `boto3` stub for Bedrock (40 tok) | **PASS** |
| 6 | **Usage & Versioned Pricing** | `uv run pytest tests/integration/test_usage_and_pricing.py tests/unit/test_foundation.py -v` | Versioned pricing with provenance, fixed-precision integer micro-USD math, unknown pricing fails closed (`422`), missing usage never coerced to zero | All 9 tests PASSED; live E2E confirmed `100*1 + 50*2 = 200 micro-USD` reconciled accurately in SQLite `usage_records` and `budget_reservations` | **PASS** |
| 7 | **Budgets & Concurrency** | `uv run pytest tests/integration/test_budgets_concurrency.py -v` + `uv run python scripts/verify_e2e_terminal.py` | Global/user/key × daily/monthly/per_request caps, atomic `BEGIN IMMEDIATE` reservations, idempotent settlement, `unknown_outcome` holds, fail-closed on DB outage | All 3 concurrency/budget tests PASSED; live Uvicorn 16-way parallel HTTP burst against `1,000 micro-USD` cap admitted `3` (`200`), denied `13` (`402`), committed `600 <= 1,000 micro-USD`, zero `503`s | **PASS** |
| 8 | **Rate Limiting** | `uv run pytest tests/unit/test_rate_limits.py -v` | Per-key sliding-window RPM, max concurrency leases, `429` rejection with headers, recovery after window expiry | Both rate-limit tests PASSED (`100%` line & branch coverage on `rate_limits/service.py`) | **PASS** |
| 9 | **Routing & Fallback** | `uv run pytest tests/e2e/test_routing_and_inference.py tests/e2e/test_provider_expansion_e2e.py -v` + `uv run python scripts/verify_e2e_terminal.py` | Deterministic provider/model/policy selection, transient `429` fallback, no fallback on `401` auth/budget/policy/post-dispatch timeout/cost-increase | All 6 E2E routing tests PASSED; live Uvicorn verified `custom-primary` `429` → `custom-secondary` `200` (`fallback_used=True`) and `401` → `502` (`0` secondary calls) | **PASS** |
| 10 | **Public & Admin API** | `uv run pytest tests/e2e/ -v` + `uv run python scripts/verify_e2e_terminal.py` | All documented endpoints, Pydantic validation, error envelopes, streaming SSE, client disconnect accounting | All 10 E2E API tests PASSED; live Uvicorn verified `/health`, `/ready`, `/v1/models`, `/v1/chat/completions` (sync + SSE), and admin CRUD/status/metrics/audit endpoints | **PASS** |
| 11 | **Audit & Observability** | `uv run pytest tests/e2e/test_streaming_and_observability.py tests/security/test_hardening_adversarial.py -v` + live process log check | Immutable redacted audit events, structured JSON logs, prompt/secret redaction, metrics JSON/Prometheus, OTEL trace redaction | All tests PASSED; live Uvicorn stdout/stderr confirmed zero leakage of admin keys or custom provider API keys | **PASS** |
| 12 | **Docker & Deployment** | `docker build -t llm-sentinel-gateway:verify .`, read-only non-root `docker run` + `docker restart` persistence check, `docker compose config --quiet && docker compose up -d --build && docker compose down -v` | Multi-stage image builds cleanly, runs as non-root `10001`, enforces `--read-only` rootfs, auto-migrates to `0006_custom_providers`, persists users & custom providers across restart, Compose passes healthcheck | `uid=10001(sentinel)`, `Read-only file system` enforced, `0006_custom_providers (head)`, `/health` & `/ready` `200`, `["DockerPersistUser"]` and `["local-ollama"]` persisted across `docker restart`, provider registry reloaded `["gemini","openrouter","bedrock","openai","anthropic","local-ollama"]`, `gateway_stopping` logged on `docker stop`, Compose healthy and torn down cleanly | **PASS** |
| 13 | **CI & Quality Gates** | `ruff format --check`, `ruff check`, `pyright`, `pytest -m "not live" --cov=sentinel --cov-report=term-missing`, `pip-audit --desc --skip-editable`, YAML parse of `.github/workflows/ci.yml` | Zero format/lint/type issues, full suite passing, zero known CVEs, valid CI workflow | 87 files formatted, Ruff 0 errors, Pyright 0 errors, **58 passed / 5 deselected (live)**, **82% total coverage**, `pip-audit`: **No known vulnerabilities found**, CI jobs `['quality-and-tests', 'docker-build']` valid | **PASS** |

---

## Defects Discovered During Terminal Verification & Fixes Applied

Executing live-process terminal verification and full regression caught four genuine defects that unit tests alone did not expose:

1. **Defect #1 — SQLite `PRAGMA journal_mode = WAL` header contention under concurrent HTTP bursts (`NullPool`)**
   - **Symptom:** Running 16 parallel HTTP requests against a live Uvicorn process caused 14 of 16 requests to fail with HTTP `503`.
   - **Root Cause:** `create_db_engine()` executed `PRAGMA journal_mode = WAL` inside the SQLAlchemy `connect` listener on every new `NullPool` connection, triggering database-header write-lock collisions across simultaneous connections.
   - **Fix (`src/sentinel/infrastructure/database/engine.py`):** Moved `PRAGMA journal_mode = WAL` to run **once** at engine initialization via `engine.raw_connection()` outside any SQLAlchemy transaction (`BEGIN` forbids changing `journal_mode`), keeping only connection-local pragmas (`foreign_keys = ON`, `busy_timeout`, `synchronous = NORMAL`) in `_on_connect`.

2. **Defect #2 — SQLite deferred `BEGIN` read-to-write lock upgrade errors under concurrency**
   - **Symptom:** Under concurrent bursts, `AuthService.authenticate_client_key()`, `UsageAndPricingService.record_usage()`, and `AuditService.record()` opened deferred `BEGIN` sessions that read first and wrote second, causing SQLite to fail immediately with `SQLITE_BUSY` without honoring `busy_timeout`.
   - **Fix (`auth/service.py`, `usage/service.py`, `audit/service.py`):** Switched standalone write transactions in `UsageAndPricingService.record_usage()` and `AuditService.record()` to `DatabaseManager.immediate_transaction()` (`BEGIN IMMEDIATE`), and separated `AuthService.authenticate_client_key()` into a pure read-only lookup followed by debounced `BEGIN IMMEDIATE` `last_used_at` updates and post-read failed-auth audit commits.

3. **Defect #3 — Nested SQLite write-lock self-deadlock on denied auth audit write**
   - **Symptom:** Wrapping the entire `authenticate_client_key()` body in `immediate_transaction()` caused invalid-key authentication to stall for 5s and return `503` when `self._audit.record()` attempted to open a second write transaction.
   - **Fix (`src/sentinel/modules/auth/service.py`):** Closed the read-only lookup session before writing failed-auth/revoked/expired/forbidden audit events, eliminating nested write locks and preventing exception rollbacks from erasing denied-auth audit logs.

4. **Defect #4 — Secondary telemetry write failures masking `budget_unverifiable` during DB outages**
   - **Symptom:** During simulated database write unavailability (`test_database_unavailable_fails_closed_for_readiness_and_billable_requests`), `last_used_at` updates and `_record_denied_usage()` raised `database_unavailable` (`503`) before/over the primary `BudgetVerificationError` (`budget_unverifiable`).
   - **Fix (`src/sentinel/modules/auth/service.py`, `src/sentinel/modules/routing/orchestrator.py`):** Made `last_used_at` updates best-effort (logging/ignoring `DatabaseUnavailableError`) and guarded `_record_denied_usage()` against `DatabaseUnavailableError` with a structured warning, ensuring billable requests always preserve the fail-closed `budget_unverifiable` error code during write outages.

---

## Reproducible Verification Entrypoint

Any developer can reproduce the complete live-process HTTP verification from the repository root:

```bash
uv run python scripts/verify_e2e_terminal.py
```

And the full automated non-live test & quality gate suite:

```bash
uv run ruff format --check src tests migrations scripts
uv run ruff check src tests migrations scripts
uv run pyright
uv run pip-audit --desc --skip-editable
uv run pytest -m "not live" --cov=sentinel --cov-report=term-missing
```
