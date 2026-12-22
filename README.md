# LLM Sentinel Gateway

**A self-hosted, BYOK (Bring Your Own Key) multi-provider LLM gateway focused on predictable spending, deterministic routing, and enforceable gateway-side budget admission controls.**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

> **Project status (`v0.1.0` + Unreleased `0.2.0` Provider Expansion & Documentation Milestone):** Core modular monolith, authentication, opt-in AES-256-GCM vault, fixed-precision integer budget reservations, rate limiting, deterministic routing/fallback, SSE streaming, operational metrics, and automated + live-process verification across **Google Gemini**, **OpenRouter**, **AWS Bedrock**, **OpenAI**, **Anthropic**, and **Custom OpenAI-Compatible** providers are implemented and verified locally ([Verification Matrix](docs/VERIFICATION_MATRIX.md)). **Live paid cloud provider smoke tests remain opt-in** (`SENTINEL_RUN_LIVE_TESTS=1`) and are not run in CI.

---

## Why LLM Sentinel Gateway?

- **One OpenAI-compatible ingress surface:** `POST /v1/chat/completions` (sync and SSE streaming) and `GET /v1/models` across six provider categories.
- **Fixed-precision integer accounting (`micro-USD`):** Zero floating-point money math (`1 USD = 1,000,000 micro-USD`), conservative ceiling rounding, and immutable versioned pricing snapshots.
- **Atomic pre-dispatch budget admission:** Multi-scope budgets (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`) enforced inside SQLite `BEGIN IMMEDIATE` transactions **before** provider dispatch.
- **Deterministic provider-level routing & fallback:** Explicit administrator-configured target lists with bounded retries, strict error classification, no automatic model substitution, and cost-increase protection.
- **BYOK credential safety & SSRF hardening:** External mounted-secret/environment/AWS-IAM resolution by default, opt-in AES-256-GCM SQLite vault with AAD binding and rotation, hardcoded HTTPS allowlists for built-in providers, and DNS-rebinding IP pinning + triple-gated local HTTP opt-in for custom providers.
- **Separated client and admin authorization:** Scoped `sgw_...` client keys (`Authorization: Bearer`) are strictly isolated from `/v1/admin/*` (`X-Admin-Key`).

**What this project is NOT:** a hosted multi-tenant SaaS, inference reseller, autonomous AI router, hard upstream provider billing cap, or formally security-certified product.

---

## Supported Providers at a Glance

| Provider | Upstream API | Auth Model | Streaming (SSE) | Automated Verification | Live Cloud Status |
| --- | --- | --- | --- | --- | --- |
| **Google Gemini** (`gemini`) | Gemini Developer API (`v1beta`) | `x-goog-api-key` | Supported | Contract + loopback TCP mock | Opt-in manual smoke |
| **OpenRouter** (`openrouter`) | `/api/v1/chat/completions` | Bearer + attribution | Supported | Contract + loopback TCP mock | Opt-in manual smoke |
| **AWS Bedrock** (`bedrock`) | `Converse` / `ConverseStream` (`boto3`) | AWS IAM chain or vault | Supported | Deterministic `boto3` doubles | Opt-in manual smoke |
| **OpenAI** (`openai`) | `/v1/chat/completions` & `/v1/models` | Bearer (+ optional Org/Project) | Supported (`include_usage`) | Contract + loopback TCP mock | Opt-in manual smoke |
| **Anthropic** (`anthropic`) | `/v1/messages` & `/v1/models` (translated) | `x-api-key` + `anthropic-version` | Supported (typed SSE + cache) | Contract + loopback TCP mock | Opt-in manual smoke |
| **Custom OpenAI-Compatible** | Admin-registered `/v1/chat/completions` | Optional or required Bearer (never plaintext in DB) | Capability-gated | Real local HTTP + live Uvicorn E2E | Operator-dependent |

See [Provider Setup Guide](docs/guides/PROVIDER_SETUP.md) for exact model catalogs, credential rules, and limitations.

---

## 60-Second Quickstart

```bash
# 1. Install locked dependencies (Python 3.12+ and uv)
uv sync --frozen --dev

# 2. Configure local secrets in .env (set SENTINEL_ADMIN_API_KEY and SENTINEL_API_KEY_PEPPER)
cp .env.example .env

# 3. Initialize SQLite schema
mkdir -p data && uv run alembic upgrade head

# 4. Export at least one provider key and start the gateway (single worker required for SQLite)
export OPENAI_API_KEY="your-key"
uv run sentinel-gateway
```

Verify readiness: `curl -fsS http://127.0.0.1:8000/ready` (or run via Docker Compose: `docker compose up --build -d`).

For full Linux/macOS/Windows setup, bootstrapping users/keys/pricing/budgets, and your first request, follow [Getting Started](docs/guides/GETTING_STARTED.md).

---

## Documentation Navigation

### User & Developer Guides (`docs/guides/`)
- **[Getting Started](docs/guides/GETTING_STARTED.md)** — Prerequisites, `uv` & Docker Compose setup, migrations, bootstrapping keys/pricing/budgets, and first request (Bash + PowerShell)
- **[Provider Setup](docs/guides/PROVIDER_SETUP.md)** — Gemini, OpenRouter, AWS Bedrock, OpenAI, Anthropic, and Custom OpenAI-Compatible configuration, model IDs, and limitations
- **[Integration Guide](docs/guides/INTEGRATION_GUIDE.md)** — Integrating Python (OpenAI SDK), Node.js (OpenAI SDK), Laravel/PHP (HTTP Client), and cURL; Chat Completions vs. Anthropic Messages distinction
- **[AI Agent Integration](docs/guides/AI_AGENT_INTEGRATION.md)** — Copy-pasteable short & detailed prompts for Claude Code, Codex, Gemini CLI, and Cursor to migrate apps safely
- **[API Reference](docs/guides/API_REFERENCE.md)** — All 29 verified operational, inference, and administrative endpoints, schemas, headers, and error codes
- **[Configuration Reference](docs/guides/CONFIGURATION.md)** — All 35 `SENTINEL_*` settings, startup invariants, and `.env` vs. `os.environ` credential rules
- **[Troubleshooting & Operations](docs/guides/TROUBLESHOOTING.md)** — Real-world setup/runtime error fixes, SQLite WAL-safe backups, and upgrade procedure
- **[Security & Limitations](docs/guides/SECURITY_AND_LIMITATIONS.md)** — Explicit boundaries (no automatic model substitution, gateway budgets ≠ upstream caps, single-instance SQLite, no tool-call response normalization)

### Runnable Integration Examples (`examples/`)
- [`examples/python_openai_sdk.py`](examples/python_openai_sdk.py) — Official OpenAI Python SDK (sync, SSE streaming, model list, error handling)
- [`examples/node_openai_sdk.mjs`](examples/node_openai_sdk.mjs) — Official OpenAI Node.js SDK (sync, SSE streaming, model list, error handling)
- [`examples/laravel_http_client.php`](examples/laravel_http_client.php) — Laravel HTTP Client service (`chat()` + SSE `streamChat()` + error handling)
- [`examples/curl_examples.sh`](examples/curl_examples.sh) — cURL client examples (models, sync with status checks, SSE streaming)
- [`examples/quickstart_curl.sh`](examples/quickstart_curl.sh) — End-to-end admin bootstrap + inference script
- [`examples/openai_sdk_example.py`](examples/openai_sdk_example.py) — Minimal zero-extra-dependency `httpx` Python client

### Architecture, Security & Verification Reference
- [ARCHITECTURE.md](ARCHITECTURE.md) — Modular monolith design, provider registry, and request lifecycle diagrams
- [THREAT_MODEL.md](THREAT_MODEL.md) — Assets, trust boundaries, SSRF/DNS-rebinding mitigations, and residual risks
- [SECURITY.md](SECURITY.md) — Security policy, file permissions, and vulnerability disclosure
- [docs/BUDGET_ACCOUNTING.md](docs/BUDGET_ACCOUNTING.md) — Fixed-precision integer micro-USD math, reservations, settlement, and unknown outcomes
- [docs/security/CREDENTIAL_VAULT_GUIDE.md](docs/security/CREDENTIAL_VAULT_GUIDE.md) — External secrets vs. opt-in AES-256-GCM vault setup & rotation
- [docs/VERIFICATION_MATRIX.md](docs/VERIFICATION_MATRIX.md) — 13-area terminal verification matrix, exact commands, evidence, and resolved defects
- [docs/MAINTAINER_WALKTHROUGH.md](docs/MAINTAINER_WALKTHROUGH.md) — Codebase deep-dive for maintainers
- [docs/adr/](docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md) — Architecture Decision Records (`ADR-001` through `ADR-005`)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) · [ROADMAP.md](ROADMAP.md) · [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
