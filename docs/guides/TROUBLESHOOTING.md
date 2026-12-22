# Troubleshooting & Operations Guide — LLM Sentinel Gateway

This guide covers common installation, migration, credential, provider, budget, and Docker issues observed in real deployments, plus SQLite operational maintenance.

---

## 1. Common Errors & Exact Fixes

| Symptom / HTTP Status | Root Cause | Exact Resolution |
| --- | --- | --- |
| `404 {"error":{"code":"http_404"}}` when opening `http://127.0.0.1:8000/` in a browser | Sentinel is an API-only gateway with no root `/` web UI (`/redoc` is also disabled). | Open `http://127.0.0.1:8000/docs` (Swagger UI when `SENTINEL_ENV != production`), `/health`, or `/ready`. |
| `503 database_unavailable` on every `/v1/admin/*` endpoint on a fresh install | SQLite tables have not been created yet (`OperationalError: no such table: ...`), or `sentinel-gateway` was started in a different working directory than where `alembic upgrade head` ran. | Stop the gateway, `cd` into the repository root, create `data/`, run `uv run alembic upgrade head`, verify `uv run alembic current` outputs `0006_custom_providers (head)`, and restart `uv run sentinel-gateway`. |
| `502 provider_auth_failed` even though you put `OPENAI_API_KEY` / `GEMINI_API_KEY` / `SENTINEL_CUSTOM_PROVIDER_<ID>_API_KEY` in `.env` | Pydantic Settings loads `SENTINEL_*` config fields from `.env`, but `ExternalCredentialResolver` reads provider API keys from **`os.environ`** (or `SENTINEL_EXTERNAL_SECRETS_DIR`). | Export the provider key in your shell before running `uv run sentinel-gateway` (Linux/macOS: `export OPENAI_API_KEY=...`; PowerShell: `$env:OPENAI_API_KEY="..."`), or run via `docker compose` (which injects `.env` into the container environment). |
| `422 pricing_unavailable` | No active versioned pricing record exists for the requested `provider` + `model_id`. Unknown pricing is intentionally never treated as `$0`. | Register pricing via `POST /v1/admin/pricing` (use `0` micro-USD explicitly for local/free models). |
| `402 budget_exceeded` | An active `global`, `user`, `api_key`, or `per_request` budget cannot cover the conservative pre-dispatch upper-bound estimate. Budget denial never triggers fallback. | Check `GET /v1/admin/budgets/{id}/status` and inspect any held `unknown_outcome` reservations via `GET /v1/admin/reservations?status_filter=unknown_outcome`. |
| `401 authentication_failed` on `/v1/admin/*` | Missing/wrong `X-Admin-Key`, `SENTINEL_ADMIN_API_KEY` unset in `.env`, or accidentally sending a client `Bearer sgw_...` token on admin routes. | Set `SENTINEL_ADMIN_API_KEY` in `.env`, restart, and send `-H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY"`. |
| `400 capability_unsupported` | Request uses a parameter/feature the target model/provider does not support (e.g., `response_format` on Anthropic/Gemini/OpenRouter/Bedrock, `temperature`/`top_p`/`stop` on OpenAI `o3-mini`/`o4-mini`, `tools` on unsupported models, or `stream=true` on a custom provider with `supports_streaming=false`). | Remove the unsupported parameter, choose a model that supports it, or update the custom provider's capability flags if the upstream server genuinely supports it. |
| `400 invalid_request` with `body.timeout_seconds: Input should be a valid integer` | `POST /v1/admin/custom-providers` requires integer `timeout_seconds` (e.g., `30`, not `30.0` or `0.5`). | Pass an integer `timeout_seconds` (`>= 1`). |
| `403 security_error` / SSRF rejection when registering or calling a custom provider | Custom providers require `https://` and public IPs by default; local `http://` and private CIDRs are denied unless explicitly opt-in allowlisted; metadata ranges (`169.254.0.0/16`, `fe80::/10`) are always blocked; HTTP 3xx redirects are blocked. | For trusted local runtimes (e.g., Ollama), set all three: `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true`, `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS='["localhost","127.0.0.1"]'`, and `allow_insecure_http: true` + `allow_private_network: true` on the provider. |
| `503 budget_unverifiable` | SQLite write lock timed out (`SENTINEL_SQLITE_BUSY_TIMEOUT_MS`) or DB file is read-only/unreachable. Billable requests fail closed. | Confirm only **one** gateway process (`--workers 1`) is accessing the SQLite file, verify disk space and write permissions on `data/`, and optionally raise `SENTINEL_SQLITE_BUSY_TIMEOUT_MS`. |
| `429 rate_limit_exceeded` | Per-key sliding-window RPM or in-flight concurrency limit reached. | Wait for the `Retry-After` header duration, or issue a key with higher `rate_limit_rpm` / `max_concurrency`. |
| Startup fails in `vault` mode (`ValidationError` / `VaultError`) | `SENTINEL_VAULT_MASTER_KEYS_JSON` is missing, malformed JSON, contains a non-32-byte key, or lacks `SENTINEL_VAULT_ACTIVE_KEY_VERSION`. Vault mode never downgrades to plaintext. | Follow [Credential Vault Guide](../security/CREDENTIAL_VAULT_GUIDE.md) to generate a valid base64-encoded 32-byte key map. |
| `504 provider_timeout` and budget remains reduced | A post-dispatch read timeout occurred; upstream execution/billing is ambiguous, so Sentinel holds `reserved_cost_micro_usd` as `unknown_outcome`. | Inspect `GET /v1/admin/reservations?status_filter=unknown_outcome` and reconcile against your upstream provider dashboard. |
| `404` when pointing an Anthropic SDK at Sentinel | Sentinel does not expose `/v1/messages`; it only exposes OpenAI-compatible `/v1/chat/completions`. | Use an OpenAI-compatible client targeting `/v1/chat/completions` with `"model": "anthropic:<model_id>"` (see [Integration Guide](INTEGRATION_GUIDE.md)). |
| Windows PowerShell: `git log` fails with `cannot spawn less` | Git's default pager `less` is not on PowerShell `PATH`. | Run `git --no-pager log --oneline -n 5` or disable pager via `git config --global core.pager ""`. |

---

## 2. Operational Maintenance

### Single-Worker SQLite Rule
Always run a single process (`uvicorn --workers 1` / `uv run sentinel-gateway`). Running multiple processes against one SQLite file is unsupported and causes write-lock contention and inconsistent in-memory rate limits.

### Online WAL-Safe SQLite Backups
Never copy an active WAL-mode SQLite file with plain `cp` while writes are occurring. Use SQLite's online backup command:

```bash
sqlite3 data/sentinel.db ".backup '/path/to/backup/sentinel-$(date -u +%Y%m%dT%H%M%SZ).db'"
chmod 600 /path/to/backup/sentinel-*.db
```

### Applying Schema Upgrades Safely
1. Back up `data/sentinel.db` using `.backup`.
2. Stop the single gateway instance.
3. Run `uv run alembic upgrade head` (automatic on container start in Docker Compose).
4. Start the gateway and verify `GET /ready` returns `200`.

### Container Hardening Reference
See [`Dockerfile`](../../Dockerfile), [`docker-compose.yml`](../../docker-compose.yml), and [Verification Matrix (Area 12)](../VERIFICATION_MATRIX.md) for non-root UID `10001`, read-only rootfs, `cap_drop: [ALL]`, and persistent `/data` volume checks.
