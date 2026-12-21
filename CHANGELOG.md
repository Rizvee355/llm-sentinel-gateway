# Changelog

All notable user-visible changes to LLM Sentinel Gateway are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [0.1.0] - 2026-12-21

### Added
- **Foundation & Persistence:** Python 3.12+ FastAPI modular monolith (`src/sentinel/`), Pydantic Settings validation, `structlog` JSON logging with strict secret and prompt redaction, `X-Request-ID` correlation middleware, request body size limits, `/health` and `/ready` endpoints, SQLite SQLAlchemy 2.x setup (`WAL`, `busy_timeout`, `foreign_keys=ON`, `BEGIN IMMEDIATE`), and Alembic migrations `0001`–`0005`.
- **Authentication & Credentials:** Gateway user and scoped API-key management (`sgw_` CSPRNG keys, keyed HMAC-SHA256 hashing, revocation, expiration, model allowlists), strictly separated `X-Admin-Key` authorization, default external credential resolver (mounted secret files, env vars, AWS IAM default chain), and opt-in AES-256-GCM encrypted SQLite vault with AAD binding and key rotation.
- **Provider Integrations:** Typed `ProviderAdapter` contract, SSRF host/region allowlists, and adapters for **Google Gemini**, **OpenRouter**, and **AWS Bedrock** (`Converse` / `ConverseStream`), backed by deterministic contract test suites and opt-in manual live smoke tests.
- **Usage, Versioned Pricing & Atomic Budgets:** Fixed-precision integer micro-USD accounting (`1 USD = 1,000,000 micro-USD`), immutable versioned pricing records with provenance, conservative pre-dispatch estimation, fail-closed unknown pricing, multi-scope budgets (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`), atomic `BEGIN IMMEDIATE` reservations, idempotent settlement, and conservative `unknown_outcome` holds for timeouts and missing usage metadata.
- **Rate Limits, Routing & Public API:** Single-instance per-key sliding-window RPM and concurrency limits, deterministic routing policies with bounded retries and policy/cost-preserving fallback, and OpenAI-compatible `POST /v1/chat/completions` (sync and SSE streaming with client disconnect accounting) and `GET /v1/models`.
- **Observability, Packaging & CI:** Real operational metrics (`/v1/admin/metrics`, `/v1/admin/metrics/prometheus`), optional redacted OpenTelemetry tracing, immutable redacted audit trail, hardened non-root `Dockerfile` and `docker-compose.yml`, GitHub Actions CI, ADRs 001–004, and complete operational and security documentation.

### Security
- Patched dependency pins to `cryptography>=50.0.0,<51.0.0` and `pytest>=9.0.3,<10.0.0` verified clean under `pip-audit`.
