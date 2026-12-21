# LLM Sentinel Gateway

**A self-hosted, BYOK (Bring Your Own Key) multi-provider LLM gateway focused on predictable spending, deterministic routing, and enforceable gateway-side budget admission controls.**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

> **Project status (`v0.1.0` Release Candidate):** Core architecture, authentication, opt-in AES-256-GCM vault, fixed-precision budget reservations, rate limiting, deterministic routing/fallback, SSE streaming, operational metrics, and contract tests for **Google Gemini**, **OpenRouter**, and **AWS Bedrock** are implemented and verified locally. **Live paid provider smoke tests have not yet been executed** and require maintainer-supplied credentials and explicit approval (see [Provider Guides](docs/PROVIDERS.md)).

---

## Why LLM Sentinel Gateway?

Developers building with multiple LLM providers need one OpenAI-compatible interface with **deterministic, auditable spending and routing controls** — without handing provider API keys to a hosted reseller or letting opaque heuristics decide what is affordable.

LLM Sentinel Gateway provides:
- **OpenAI-compatible API surface:** `POST /v1/chat/completions` (sync and SSE streaming) and `GET /v1/models`.
- **Fixed-precision integer accounting (`micro-USD`):** Zero floating-point money arithmetic (`1 USD = 1,000,000 micro-USD`) with conservative ceiling rounding and immutable versioned pricing snapshots.
- **Atomic pre-dispatch budget reservations:** Multi-scope budgets (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`) enforced inside SQLite `BEGIN IMMEDIATE` transactions **before** any provider adapter is called.
- **Honest accounting for ambiguous outcomes:** Clearly distinguishes *estimated cost*, *reserved cost*, *provider-reported usage*, *reconciled cost*, and *unknown outcomes* (timeouts/disconnects/missing usage metadata are held conservatively rather than blindly refunded or treated as `$0`).
- **Deterministic routing & policy-preserving fallback:** Explicit provider/model priority chains with bounded retries, error classification, no fallback on auth/validation/budget/policy errors, and a default guard blocking cost increases on fallback.
- **BYOK credential safety:** External environment/mounted-secret/AWS-IAM-chain resolution by default, plus an opt-in AES-256-GCM encrypted SQLite vault with AAD binding, external master keys, and versioned key rotation.
- **Separated client and admin authorization:** Gateway client API keys (`sgw_...`) are one-way keyed-hashed and scoped; administrative routes (`/v1/admin/*`) strictly require `X-Admin-Key`.

**What this project is NOT:** an inference reseller, API-key marketplace, hosted multi-tenant SaaS, autonomous AI router, model host, or a guarantee of provider-side hard billing caps.

---

## Supported Providers Matrix

| Provider | API / Transport | Auth Model | Streaming (SSE) | Contract Tests | Live Verification |
| --- | --- | --- | --- | --- | --- |
| **Google Gemini** | Official Gemini Developer API (`v1beta` `generateContent` / `streamGenerateContent`) via `httpx` | `x-goog-api-key` header (external env/file or vault) | Supported | Passing (`respx`) | Pending manual smoke test |
| **OpenRouter** | Official Chat Completions API (`/api/v1/chat/completions`) via `httpx` | Bearer token + attribution headers (external env/file or vault) | Supported (handles keep-alives & mid-stream errors) | Passing (`respx`) | Pending manual smoke test |
| **AWS Bedrock** | Official Bedrock Runtime `Converse` / `ConverseStream` via `boto3` | AWS IAM / default credential chain (or optional vault credentials) | Supported | Passing (controlled doubles) | Pending manual smoke test |

See [docs/PROVIDERS.md](docs/PROVIDERS.md) for model catalogs, capability boundaries, official doc references, and manual opt-in live smoke test instructions.

---

## Quickstart (Local with `uv`)

### Prerequisites
- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/) (for reproducible locked installs)

### 1. Clone and install dependencies
```bash
git clone <repository-url> llm-sentinel-gateway
cd llm-sentinel-gateway
uv sync --frozen --dev
```

### 2. Configure local environment
```bash
cp .env.example .env
# Edit .env to set strong random values for:
#   SENTINEL_ADMIN_API_KEY
#   SENTINEL_API_KEY_PEPPER
# And configure at least one provider credential (e.g., GEMINI_API_KEY)
```

### 3. Initialize SQLite database via Alembic migrations
```bash
uv run alembic upgrade head
```

### 4. Start the gateway (single worker required for SQLite MVP)
```bash
uv run sentinel-gateway
```

### 5. Verify health and readiness
```bash
curl -s http://127.0.0.1:8000/health
curl -s http://127.0.0.1:8000/ready
```

### 6. Bootstrap a user, API key, pricing record, and budget
See [examples/quickstart_curl.sh](examples/quickstart_curl.sh) and [examples/openai_sdk_example.py](examples/openai_sdk_example.py) for complete copy-pasteable flows.

---

## Quickstart (Docker Compose)

```bash
cp .env.example .env
# Populate SENTINEL_ADMIN_API_KEY, SENTINEL_API_KEY_PEPPER, and your provider key(s) in .env
docker compose up --build -d
curl -s http://127.0.0.1:8000/ready
```

The container runs as a non-root user (`sentinel`, UID `10001`), mounts a persistent volume for `/data/sentinel.db`, runs `alembic upgrade head` on startup, drops all Linux capabilities, and enforces a single `uvicorn --workers 1` process.

---

## Important Limitations & Honest Boundaries

1. **Gateway-side admission control ≠ provider billing cap:** Gateway budget enforcement prevents admitting requests estimated to exceed configured limits, but cannot guarantee a provider will never bill more than an estimate. Provider tokenizers differ from pre-dispatch heuristics, usage metadata may be delayed or omitted, and post-dispatch timeouts leave billing outcomes ambiguous. See [docs/BUDGET_ACCOUNTING.md](docs/BUDGET_ACCOUNTING.md).
2. **Single-instance SQLite deployment only:** SQLite (`WAL` + `BEGIN IMMEDIATE`) provides strict concurrency safety within a single gateway instance (`--workers 1`). Multi-worker or multi-instance horizontal scaling and Redis-backed distributed rate limiting are **not supported** in `v0.1.0`.
3. **No live provider spend run in CI:** All automated CI tests are deterministic and use controlled test doubles (`respx` / fake Bedrock runtime clients). Run opt-in live smoke tests manually with your own provider account before trusting live provider behavior.
4. **No formal security certification:** See [THREAT_MODEL.md](THREAT_MODEL.md) and [SECURITY.md](SECURITY.md) for verified controls and residual risks.

---

## Documentation Index

- [ARCHITECTURE.md](ARCHITECTURE.md) — Modular monolith design, dependency direction, and request lifecycle diagrams
- [THREAT_MODEL.md](THREAT_MODEL.md) — Assets, trust boundaries, abuse cases, mitigations, and residual risks
- [SECURITY.md](SECURITY.md) — Security posture, file permissions, vault key-loss warnings, and disclosure policy
- [docs/API_REFERENCE.md](docs/API_REFERENCE.md) — Public OpenAI-compatible, operational, and admin API reference
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — Environment variable reference and validation rules
- [docs/PROVIDERS.md](docs/PROVIDERS.md) — Gemini, OpenRouter, and AWS Bedrock integration & live smoke guides
- [docs/security/CREDENTIAL_VAULT_GUIDE.md](docs/security/CREDENTIAL_VAULT_GUIDE.md) — External secrets vs opt-in AES-256-GCM vault setup & rotation
- [docs/BUDGET_ACCOUNTING.md](docs/BUDGET_ACCOUNTING.md) — Fixed-precision micro-USD math, reservations, settlement, and unknown outcomes
- [docs/DEPLOYMENT_AND_TROUBLESHOOTING.md](docs/DEPLOYMENT_AND_TROUBLESHOOTING.md) — Deployment, backups, migrations, and troubleshooting
- [docs/MAINTAINER_WALKTHROUGH.md](docs/MAINTAINER_WALKTHROUGH.md) — Maintainer deep-dive across the 5 critical code paths
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) — Stage-by-stage verification log and evidence
- [ROADMAP.md](ROADMAP.md) · [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
