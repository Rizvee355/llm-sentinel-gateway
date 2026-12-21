# LLM Sentinel Gateway

**A self-hosted, BYOK (Bring Your Own Key) multi-provider LLM gateway focused on predictable spending, deterministic routing, and enforceable gateway-side budget admission controls.**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

> **Project status (`v0.1.0` + Unreleased `0.2.0` Provider Expansion Candidate):** Core architecture, authentication, opt-in AES-256-GCM vault, fixed-precision budget reservations, rate limiting, deterministic routing/fallback, SSE streaming, operational metrics, and contract/real-HTTP tests for **Google Gemini**, **OpenRouter**, **AWS Bedrock**, **OpenAI**, **Anthropic**, and **Custom OpenAI-Compatible** providers are implemented and verified locally (see [docs/VERIFICATION_MATRIX.md](docs/VERIFICATION_MATRIX.md)). **Live paid cloud provider smoke tests have not yet been executed** and remain opt-in (`SENTINEL_RUN_LIVE_TESTS=1`).

---

## Why LLM Sentinel Gateway?

Developers building with multiple LLM providers need one OpenAI-compatible interface with **deterministic, auditable spending and routing controls** — without handing provider API keys to a hosted reseller or letting opaque heuristics decide what is affordable.

LLM Sentinel Gateway provides:
- **OpenAI-compatible API surface:** `POST /v1/chat/completions` (sync and SSE streaming) and `GET /v1/models`.
- **Six provider categories behind one unified policy & budget pipeline:** Google Gemini, OpenRouter, AWS Bedrock, native OpenAI, native Anthropic Messages API, and configurable Custom OpenAI-Compatible endpoints (e.g., local Ollama/vLLM or self-hosted remote inference gateways).
- **Fixed-precision integer accounting (`micro-USD`):** Zero floating-point money arithmetic (`1 USD = 1,000,000 micro-USD`) with conservative ceiling rounding and immutable versioned pricing snapshots.
- **Atomic pre-dispatch budget reservations:** Multi-scope budgets (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`) enforced inside SQLite `BEGIN IMMEDIATE` transactions **before** any provider adapter is called.
- **Honest accounting for ambiguous outcomes:** Clearly distinguishes *estimated cost*, *reserved cost*, *provider-reported usage*, *reconciled cost*, and *unknown outcomes* (timeouts/disconnects/missing usage metadata are held conservatively rather than blindly refunded or treated as `$0`).
- **Deterministic routing & policy-preserving fallback:** Explicit provider/model priority chains with bounded retries, error classification, no fallback on auth/validation/budget/policy errors, and a default guard blocking cost increases on fallback.
- **BYOK credential safety & SSRF hardening:** External environment/mounted-secret/AWS-IAM-chain resolution by default, opt-in AES-256-GCM encrypted SQLite vault with AAD binding and key rotation, hardcoded official HTTPS host allowlists for built-in providers, and DNS-rebinding IP pinning + triple-gated local HTTP opt-in for custom providers.
- **Separated client and admin authorization:** Gateway client API keys (`sgw_...`) are one-way keyed-hashed and scoped; administrative routes (`/v1/admin/*`) strictly require `X-Admin-Key`.

**What this project is NOT:** an inference reseller, API-key marketplace, hosted multi-tenant SaaS, autonomous AI router, model host, or a guarantee of provider-side hard billing caps.

---

## Supported Providers Matrix

| Provider | API / Transport | Auth Model | Streaming (SSE) | Automated Verification | Live Cloud Verification |
| --- | --- | --- | --- | --- | --- |
| **Google Gemini** | Official Gemini Developer API (`v1beta` `generateContent` / `streamGenerateContent`) via `httpx` | `x-goog-api-key` header (external env/file or vault) | Supported | Passing (`respx` + real TCP loopback mock) | Pending manual opt-in smoke test |
| **OpenRouter** | Official Chat Completions API (`/api/v1/chat/completions`) via `httpx` | Bearer token + attribution headers (external env/file or vault) | Supported (keep-alives & mid-stream errors) | Passing (`respx` + real TCP loopback mock) | Pending manual opt-in smoke test |
| **AWS Bedrock** | Official Bedrock Runtime `Converse` / `ConverseStream` via `boto3` | AWS IAM / default credential chain (or optional vault) | Supported | Passing (deterministic `boto3` doubles) | Pending manual opt-in smoke test |
| **OpenAI (Native)** | Official Chat Completions (`/v1/chat/completions`) & `/v1/models` via `httpx` | `Authorization: Bearer` + optional Org/Project (external or vault) | Supported (`stream_options.include_usage`) | Passing (`respx` + real TCP loopback mock) | Pending manual opt-in smoke test |
| **Anthropic (Native)** | Official Messages API (`/v1/messages`) & `/v1/models` via `httpx` | `x-api-key` + `anthropic-version` (`2023-06-01`) (external or vault) | Supported (native typed SSE + cache tokens) | Passing (`respx` + real TCP loopback mock) | Pending manual opt-in smoke test |
| **Custom OpenAI-Compatible** | Admin-registered `/v1/chat/completions` & optional `/v1/models` via `httpx` with SSRF/IP pinning | Optional or required Bearer token (external env/file or vault; never plaintext in DB) | Capability-gated (`supports_streaming`) | Passing (real local HTTP server + live Uvicorn E2E) | Operator-dependent (endpoints vary) |

See [docs/PROVIDERS.md](docs/PROVIDERS.md) for model catalogs, capability boundaries, custom provider SSRF rules, official doc references, and opt-in live smoke test instructions.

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
# And configure at least one provider credential (e.g., OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY)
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

### 6. Integrate into an independent project (OpenAI SDK drop-in)
Any project using the official OpenAI Python or Node SDK can route through LLM Sentinel Gateway by pointing `base_url` to the gateway and authenticating with a gateway-issued `sgw_...` API key:

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key="sgw_live_your_gateway_api_key",
)

resp = client.chat.completions.create(
    model="openai:gpt-4.1-mini",  # or "anthropic:claude-sonnet-4-20250514", "gemini-2.5-flash", "local-ollama:qwen3:8b", or a routing policy alias
    messages=[{"role": "user", "content": "Summarize our budget policy."}],
    max_tokens=256,
)
print(resp.choices[0].message.content)
```

See [examples/quickstart_curl.sh](examples/quickstart_curl.sh) and [examples/openai_sdk_example.py](examples/openai_sdk_example.py) for complete bootstrap scripts.

---

## Quickstart (Docker Compose)

```bash
cp .env.example .env
# Populate SENTINEL_ADMIN_API_KEY, SENTINEL_API_KEY_PEPPER, and your provider key(s) in .env
docker compose up --build -d
curl -s http://127.0.0.1:8000/ready
```

The container runs as a non-root user (`sentinel`, UID `10001`), enforces a read-only root filesystem, mounts a persistent volume for `/data/sentinel.db`, runs `alembic upgrade head` on startup, drops all Linux capabilities, and runs a single `uvicorn --workers 1` process.

---

## Verification & Quality Gates

```bash
# Static checks, typing, dependency vulnerability audit, and full non-live test suite
uv run ruff format --check src tests migrations scripts
uv run ruff check src tests migrations scripts
uv run pyright
uv run pip-audit --desc --skip-editable
uv run pytest -m "not live" --cov=sentinel --cov-report=term-missing

# Reproducible live-process Uvicorn + local mock HTTP server E2E verification
uv run python scripts/verify_e2e_terminal.py
```

See [docs/VERIFICATION_MATRIX.md](docs/VERIFICATION_MATRIX.md) for the complete 13-area terminal verification matrix and observed evidence.

---

## Important Limitations & Honest Boundaries

1. **Gateway-side admission control ≠ provider billing cap:** Gateway budget enforcement prevents admitting requests estimated to exceed configured limits, but cannot guarantee a provider will never bill more than an estimate. Provider tokenizers differ from pre-dispatch heuristics, usage metadata may be delayed or omitted, and post-dispatch timeouts leave billing outcomes ambiguous. See [docs/BUDGET_ACCOUNTING.md](docs/BUDGET_ACCOUNTING.md).
2. **Single-instance SQLite deployment only:** SQLite (`WAL` + `BEGIN IMMEDIATE`) provides strict concurrency safety within a single gateway instance (`--workers 1`). Multi-worker or multi-instance horizontal scaling and Redis-backed distributed rate limiting are **not supported**.
3. **OpenAI-compatible endpoint variance:** Third-party OpenAI-compatible servers (Ollama, vLLM, LiteLLM, custom gateways) vary widely in streaming usage chunks, structured output support, and error schemas. Configure per-provider capability flags accurately and expect conservative budget holds when upstream usage is omitted.
4. **No live cloud provider spend run in CI:** All automated CI and terminal tests use controlled test doubles or local mock HTTP servers. Run opt-in live smoke tests manually with your own provider account before relying on live cloud integrations.
5. **No formal security certification:** See [THREAT_MODEL.md](THREAT_MODEL.md) and [SECURITY.md](SECURITY.md) for verified controls and residual risks.

---

## Documentation Index

- [ARCHITECTURE.md](ARCHITECTURE.md) — Modular monolith design, dependency direction, and request lifecycle diagrams
- [THREAT_MODEL.md](THREAT_MODEL.md) — Assets, trust boundaries, abuse cases, SSRF/DNS-rebinding controls, and residual risks
- [SECURITY.md](SECURITY.md) — Security posture, file permissions, custom-provider network warnings, vault custody, and disclosure policy
- [docs/VERIFICATION_MATRIX.md](docs/VERIFICATION_MATRIX.md) — 13-area terminal verification matrix, exact commands, evidence, and defects resolved
- [docs/API_REFERENCE.md](docs/API_REFERENCE.md) — Public OpenAI-compatible, operational, and admin API reference
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — Environment variable reference and validation rules
- [docs/PROVIDERS.md](docs/PROVIDERS.md) — Gemini, OpenRouter, AWS Bedrock, OpenAI, Anthropic, and Custom OpenAI-Compatible guides
- [docs/security/CREDENTIAL_VAULT_GUIDE.md](docs/security/CREDENTIAL_VAULT_GUIDE.md) — External secrets vs opt-in AES-256-GCM vault setup & rotation
- [docs/BUDGET_ACCOUNTING.md](docs/BUDGET_ACCOUNTING.md) — Fixed-precision micro-USD math, reservations, settlement, and unknown outcomes
- [docs/DEPLOYMENT_AND_TROUBLESHOOTING.md](docs/DEPLOYMENT_AND_TROUBLESHOOTING.md) — Deployment, backups, migrations, and troubleshooting
- [docs/MAINTAINER_WALKTHROUGH.md](docs/MAINTAINER_WALKTHROUGH.md) — Maintainer deep-dive across the critical code paths
- [docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md](docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md) — Provider expansion & custom SSRF ADR (plus ADRs 001–004)
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) · [ROADMAP.md](ROADMAP.md) · [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md)

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
