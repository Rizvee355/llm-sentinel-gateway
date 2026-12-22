# Changelog

All notable user-visible changes to LLM Sentinel Gateway are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [Unreleased] (Next Release Milestone — `0.2.0` candidate, not yet tagged)

### Added
- **Native OpenAI Adapter (`openai`):** Official `/v1/chat/completions` and `/v1/models` integration with `Authorization: Bearer`, optional `OpenAI-Organization` / `OpenAI-Project` headers, `max_completion_tokens`, reasoning-model capability guards (`o3-mini`, `o4-mini`), SSE `stream_options: {"include_usage": true}` usage extraction, cached/reasoning token normalization, and model discovery.
- **Native Anthropic Messages Adapter (`anthropic`):** Official `/v1/messages` and `/v1/models` integration with `x-api-key` and `anthropic-version` (`2023-06-01`), deliberate translation layer (top-level `system` blocks, strict `user`-first message ordering, explicit rejection of unsupported `response_format` and simultaneous `temperature` + `top_p`), `cache_creation_input_tokens` / `cache_read_input_tokens` conservative prompt accounting, native typed SSE event parser, and HTTP `529` overloaded transient classification.
- **Configurable Custom OpenAI-Compatible Providers:** Dynamic SQLite-persisted provider system (Alembic migration `0006_custom_providers`, `POST/GET/DELETE /v1/admin/custom-providers`, `POST /v1/admin/providers/{provider_id}/discover-models`) supporting both optional-key local runtimes (e.g., Ollama) and authenticated remote OpenAI-compatible endpoints without storing plaintext keys in SQLite.
- **Custom Provider SSRF & DNS-Rebinding Hardening (`ssrf.py`):** HTTPS-by-default enforcement, triple-gated local HTTP opt-in, default denial of private/loopback networks with explicit host/CIDR allowlisting, unconditional metadata/link-local blocking, DNS resolution validation with IP-pinned outbound URLs + `Host` + TLS `sni_hostname`, redirect blocking (`follow_redirects=False`), and strict custom-header sanitization.
- **Provider Expansion Tests & Live-Process E2E Verifier:** Dedicated contract, real-HTTP loopback transport, E2E, and security test suites for OpenAI, Anthropic, and custom providers (`58` passing non-live tests, `5` opt-in `@pytest.mark.live` smoke tests), plus reproducible live-process Uvicorn verification script (`scripts/verify_e2e_terminal.py`) and 13-area `docs/VERIFICATION_MATRIX.md`.
- **Developer Documentation & Integration Suite (`docs/guides/` & `examples/`):** Reorganized user documentation into eight focused guides (`GETTING_STARTED.md`, `PROVIDER_SETUP.md`, `INTEGRATION_GUIDE.md`, `AI_AGENT_INTEGRATION.md`, `API_REFERENCE.md`, `CONFIGURATION.md`, `TROUBLESHOOTING.md`, `SECURITY_AND_LIMITATIONS.md`), added reusable short and detailed AI coding-agent migration prompts, and added verified integration examples for Python OpenAI SDK (`examples/python_openai_sdk.py`), Node.js OpenAI SDK (`examples/node_openai_sdk.mjs`), Laravel/PHP HTTP Client (`examples/laravel_http_client.php`), and cURL (`examples/curl_examples.sh`).
- **Architecture Decision Record:** Added `docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md`.

### Fixed
- **SQLite Concurrency Hardening under HTTP Bursts:** Moved `PRAGMA journal_mode = WAL` to one-time raw-connection initialization at engine startup (eliminating per-connection `NullPool` header contention), switched standalone write paths in `UsageAndPricingService` and `AuditService` to `BEGIN IMMEDIATE`, and separated read-only API-key verification from debounced `BEGIN IMMEDIATE` `last_used_at` updates and failed-auth audit writes.
- **Fail-Closed Error Preservation During DB Outages:** Guarded best-effort `last_used_at` and secondary denied-usage writes against `DatabaseUnavailableError` so database write outages consistently surface `503 budget_unverifiable` on billable requests.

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
