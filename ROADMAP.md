# Roadmap — LLM Sentinel Gateway

## Implemented (`v0.1.0`)

- Modular monolith architecture (`src/sentinel/`) with strict core/module/infrastructure/API boundaries
- SQLite-first persistence with SQLAlchemy 2.x, WAL mode, `busy_timeout`, `BEGIN IMMEDIATE` atomic transactions, and Alembic migrations (`0001`–`0005`)
- Gateway user and API-key lifecycle (`sgw_` CSPRNG generation, keyed HMAC-SHA256 hashing, scopes, model allowlists, revocation, expiration) with separated admin authentication (`X-Admin-Key`)
- Dual BYOK credential resolution: external mounted secrets/env/AWS-IAM-chain (default) + opt-in AES-256-GCM encrypted SQLite vault with AAD binding and key rotation
- Provider abstraction and initial three adapters with contract test suites:
  - Google Gemini (`v1beta` `generateContent` / `streamGenerateContent`)
  - OpenRouter (`/api/v1/chat/completions`, slug and routing-extension preservation, mid-stream error handling)
  - AWS Bedrock (`Converse` / `ConverseStream` via `boto3` IAM credential chain)
- Immutable versioned pricing records with provenance and fixed-precision integer micro-USD cost calculation
- Multi-scope budgets (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`), atomic pre-dispatch reservations, idempotent settlement, and conservative holds for unknown/ambiguous outcomes
- Single-instance per-key sliding-window RPM and concurrency admission limits
- Deterministic routing policies, bounded retries, policy-preserving fallback, and fallback cost-increase guard
- OpenAI-compatible `POST /v1/chat/completions` (sync and SSE streaming with client disconnect accounting) and `GET /v1/models`
- Operational visibility: `/health`, `/ready`, redacted `structlog` JSON logging, admin-protected JSON/Prometheus metrics, optional redacted OpenTelemetry tracing, and audit trail
- Non-root Docker image, hardened Docker Compose, and GitHub Actions CI

## Implemented (`Unreleased` / Next Milestone `0.2.0` Candidate)

- Native **OpenAI** Chat Completions adapter (`openai`) with reasoning-model capability guards, SSE `include_usage`, cached/reasoning token accounting, and model discovery
- Native **Anthropic** Messages API adapter (`anthropic`) with explicit translation layer (top-level `system`, content blocks, cache token accounting, typed SSE event parser, HTTP `529` overloaded transient classification)
- Configurable **Custom OpenAI-Compatible** provider system (SQLite-persisted via Alembic `0006_custom_providers`, admin CRUD + model discovery endpoints, optional API key resolution, capability-aware request guards)
- Defense-in-depth SSRF & DNS-rebinding IP-pinning controls for custom endpoints (`ssrf.py`), triple-gated local HTTP opt-in, unconditional cloud metadata blocking, and strict custom header sanitization
- SQLite concurrency hardening eliminating per-connection WAL header contention and deferred read-to-write lock upgrades under concurrent HTTP bursts
- Live-process terminal end-to-end verification suite (`scripts/verify_e2e_terminal.py`) and full 13-area `docs/VERIFICATION_MATRIX.md`

## Planned (Future, Subject to Approved ADRs)

- Maintainer-executed opt-in live smoke verification against personal Gemini, OpenRouter, AWS Bedrock, OpenAI, and Anthropic accounts (`SENTINEL_RUN_LIVE_TESTS=1`)
- Tool/function calling normalization across providers that safely support equivalent schemas
- Optional PostgreSQL persistence backend behind existing repository/transaction boundaries (ADR required)
- Optional Redis-backed distributed rate limiting for multi-instance deployments (ADR required)
- Reconciliation CLI / background job for reviewing and resolving `unknown_outcome` reservations against provider billing exports
- Automated pricing catalog sync helper with explicit operator approval workflow

## Explicitly Out of Scope

- Hosted multi-tenant SaaS or inference resale marketplace
- Central key management service (KMS) replacement
- Billing, invoicing, or payment subscriptions
- Kubernetes manifests or microservices decomposition
- Frontend web dashboard
- Autonomous/AI-driven routing or LLM-based budget/safety decisions
- Arbitrary untrusted provider plugin execution
- Claims of provider-enforced hard spending caps
