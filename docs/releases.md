# Releases & Version History

LLM Sentinel Gateway uses Semantic Versioning with a single source of truth across `pyproject.toml`, `src/sentinel/__init__.py`, `/health`, `/ready`, `CHANGELOG.md`, Git tags, and container tags.

Full changelog: [CHANGELOG.md on GitHub](https://github.com/Rizvee355/llm-sentinel-gateway/blob/main/CHANGELOG.md) · Releases: [GitHub Releases](https://github.com/Rizvee355/llm-sentinel-gateway/releases)

---

## `v0.2.1` — 2026-12-24 (Current Release)

### Maintenance & Reliability Hardening
- **Schema- and Migration-Aware `/ready` Probe:** Verifies all required ORM tables and Alembic head revision state so empty, partially migrated, or outdated SQLite databases return HTTP `503` (`schema_not_ready` / `migrations_pending`) instead of falsely reporting `ready`.
- **Sanitized Database Error Diagnostics:** Classifies `OperationalError` causes (`missing_schema`, `lock_timeout`, `file_unavailable`, `operational_error`), logs redacted DBAPI details without bound SQL parameters, and returns distinct safe `503` messages without exposing internal database details or secrets.
- **Startup Database Observability:** Emits the resolved SQLite path, schema/migration readiness state, and admin auth configuration status in `gateway_starting` (plus `gateway_database_not_ready` warnings when unready), and preserves `sentinel.*` logging across in-process Alembic runs.
- **Admin Auth Hardening:** Normalizes surrounding whitespace/CRLF consistently on `SENTINEL_ADMIN_API_KEY` and `X-Admin-Key`, rejects embedded line breaks, treats whitespace-only configured keys as unconfigured (`403`), uses UTF-8 constant-time `hmac.compare_digest`, and prevents audit-table write failures from replacing `401`/`403` denials with `503`.

---

## `v0.2.0` — 2026-12-24

### Highlights
- **Tool / Function Calling (`tool_calls` / `tool_use`):** Request, response, and SSE streaming normalization across OpenAI chat models, Anthropic, OpenRouter, and opt-in custom OpenAI-compatible providers (`supports_tools=true`), with tool schemas counted in pre-dispatch token estimation.
- **Native Anthropic Messages API Ingress (`POST /v1/messages`):** Accepts `x-api-key` or `Authorization: Bearer`, translates `system`, `messages`, `tools`, `tool_use`, `tool_result`, typed Anthropic SSE events, and Anthropic error envelopes through Sentinel's full auth, routing, budget, and audit pipeline.
- **Provider Expansion:** Native OpenAI, native Anthropic Messages, and dynamic Custom OpenAI-Compatible providers with per-request DNS validation, IP-pinned outbound URLs (`Host` + TLS `sni_hostname`), redirect blocking, and triple-gated local HTTP opt-in.
- **SQLite Concurrency Hardening:** One-time WAL header initialization at engine startup and `BEGIN IMMEDIATE` across standalone write paths, verified under a 16-way concurrent HTTP budget race.
- **Standalone Distribution:** Bundled Alembic migrations inside the Python wheel (`sentinel-gateway migrate`), hardened non-root GHCR container publishing workflow, canonical Apache-2.0 `LICENSE`, root `llms.txt`, and this MkDocs Material documentation site.

### Known Early-Stage Limitations
- Single-instance, single-worker (`--workers 1`) SQLite only; no Redis or multi-replica clustering.
- Multimodal media blocks (`image`, `image_url`, `audio`, `document`) are explicitly rejected (`400 multimodal_unsupported`).
- Gateway budgets are pre-dispatch admission controls, not guaranteed upstream provider billing caps.
- No web admin UI (REST `/v1/admin/*` + FastAPI `/docs`) and no formal third-party penetration test.

---

## `v0.1.0` — 2026-12-21 (Initial Foundation Milestone)

- Core FastAPI modular monolith, SQLAlchemy 2.x + Alembic migrations `0001`–`0005`, HMAC-SHA256 `sgw_...` client auth, isolated `X-Admin-Key`, external credentials + opt-in AES-256-GCM vault, Gemini / OpenRouter / AWS Bedrock adapters, integer `micro-USD` budgets, per-key RPM/concurrency rate limits, deterministic routing, SSE streaming with disconnect accounting, redacted logging/OTEL, and hardened Docker packaging.
