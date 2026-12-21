# Deployment & Troubleshooting Guide

## Local Development Deployment (`uv`)

```bash
uv sync --frozen --dev
cp .env.example .env
# Edit .env with strong random SENTINEL_ADMIN_API_KEY and SENTINEL_API_KEY_PEPPER
chmod 600 .env
uv run alembic upgrade head
uv run sentinel-gateway
```

> **Single-Worker Rule:** Always run `uvicorn --workers 1` with SQLite. Multiple worker processes are not supported in `v0.1.0`.

---

## Container Deployment (Docker & Docker Compose)

```bash
cp .env.example .env
# Populate .env locally (never commit .env)
docker compose up --build -d
docker compose ps
curl -s http://127.0.0.1:8000/health
curl -s http://127.0.0.1:8000/ready
```

Container hardening properties in `Dockerfile` and `docker-compose.yml`:
- Runs as non-root user `sentinel` (UID `10001`).
- Runs `alembic upgrade head` automatically via `scripts/docker-entrypoint.sh`.
- Drops all Linux capabilities (`cap_drop: [ALL]`), enables `no-new-privileges:true`, and uses a `read_only: true` root filesystem with persistent volume `/data`.
- Binds port `127.0.0.1:8000:8000` by default. Terminate TLS via a reverse proxy before exposing externally, and restrict `/v1/admin/*` to internal operator networks.

### SQLite Backup Procedure (Online WAL-Safe)
```bash
sqlite3 data/sentinel.db ".backup '/path/to/backup/sentinel-$(date -u +%Y%m%dT%H%M%SZ).db'"
chmod 600 /path/to/backup/sentinel-*.db
```

---

## Troubleshooting

| Symptom / HTTP Status | Cause | Resolution |
| --- | --- | --- |
| `422 pricing_unavailable` | No active pricing record registered for the requested `provider:model_id`. | Register pricing via `POST /v1/admin/pricing` (unknown pricing is intentionally never treated as free). |
| `402 budget_exceeded` | Active `global`, `user`, `api_key`, or `per_request` budget cannot cover the upper-bound estimate. | Inspect committed vs remaining spend via `GET /v1/admin/budgets/{id}/status`, inspect held `unknown_outcome` reservations via `GET /v1/admin/reservations`, or adjust policy limits. |
| `401 authentication_failed` on `/v1/admin/*` | Missing or incorrect `X-Admin-Key`, or using a client `Bearer sgw_...` key on admin routes. | Pass `X-Admin-Key: $SENTINEL_ADMIN_API_KEY` (ensure `SENTINEL_ADMIN_API_KEY` is configured in `.env`). |
| `503 budget_unverifiable` | SQLite file is locked beyond `SENTINEL_SQLITE_BUSY_TIMEOUT_MS` or unreachable. | Confirm only ONE gateway worker is running (`--workers 1`), check disk space/permissions on `/data`, or increase `SENTINEL_SQLITE_BUSY_TIMEOUT_MS`. |
| Startup error in `vault` mode (`VaultError` / Pydantic validation) | `SENTINEL_VAULT_MASTER_KEYS_JSON` missing, invalid JSON, non-32-byte key, or active version absent. | Generate a 32-byte base64 key per [Credential Vault Guide](security/CREDENTIAL_VAULT_GUIDE.md). Never attempt plaintext downgrade. |
| `502 provider_auth_failed` | Upstream provider rejected credentials (`401`/`403`) or credentials are missing in external/vault mode. | Verify `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, or AWS IAM permissions. Auth errors intentionally never trigger fallback. |
| `429 rate_limit_exceeded` | Per-key RPM or in-flight concurrency ceiling reached. | Respect the `Retry-After` header or raise per-key overrides when issuing the key. |
