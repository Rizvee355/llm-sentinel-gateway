<div align="center">

<img src="docs/assets/hero-banner.svg" alt="LLM Sentinel Gateway — Self-Hosted BYOK Multi-Provider LLM Gateway" width="100%" />

<br />

**One OpenAI-compatible self-hosted gateway across six LLM provider integrations — with atomic `micro-USD` budget reservations, deterministic provider-level fallback, and defense-in-depth BYOK credential security.**

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-Modular%20Monolith-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-WAL%20%2B%20BEGIN%20IMMEDIATE-003B57?logo=sqlite&logoColor=white" alt="SQLite WAL" />
  <a href="docs/VERIFICATION_MATRIX.md"><img src="https://img.shields.io/badge/Tests-58%20passing%20(non--live)-10b981" alt="58 non-live tests passing" /></a>
  <img src="https://img.shields.io/badge/Quality-Ruff%20%C2%B7%20Pyright%20%C2%B7%200%20CVEs-38bdf8" alt="Ruff, Pyright, 0 CVEs" />
</p>

<p>
  <a href="#demo-video">Demo Video</a> &nbsp;&bull;&nbsp;
  <a href="#the-problem--solution">Problem &amp; Solution</a> &nbsp;&bull;&nbsp;
  <a href="#key-features">Key Features</a> &nbsp;&bull;&nbsp;
  <a href="#supported-providers">Providers</a> &nbsp;&bull;&nbsp;
  <a href="#architecture">Architecture</a> &nbsp;&bull;&nbsp;
  <a href="#quick-start">Quick Start</a> &nbsp;&bull;&nbsp;
  <a href="#developer-integrations">Integrations</a> &nbsp;&bull;&nbsp;
  <a href="#security--explicit-limitations">Security &amp; Limits</a> &nbsp;&bull;&nbsp;
  <a href="#documentation">Docs</a>
</p>

</div>

---

> **Current Status (`v0.1.0` + Unreleased `0.2.0` Expansion Candidate):** All core modules, six provider integrations, 58 automated non-live tests (`82%` coverage), live-process terminal E2E verification, and hardened Docker/Compose builds are verified locally ([Verification Matrix](docs/VERIFICATION_MATRIX.md)). Paid live cloud provider smoke tests remain opt-in (`SENTINEL_RUN_LIVE_TESTS=1`) and are not run automatically.

---

## Demo Video

<div align="center">
  <img src="docs/assets/demo-video-placeholder.svg" alt="LLM Sentinel Gateway — 68-Second Product Introduction Video Preview" width="88%" />
  <br />
  <sub><strong>Product Introduction Video (68 s · 1920×1080 · 30 FPS · H.264/AAC · 15.6 MB)</strong> — Rendered locally to <code>video-project/output/llm-sentinel-gateway-launch.mp4</code></sub>
</div>

<br />

The 68-second architectural introduction covers:

1. **Identity & Control Plane** — Self-hosted BYOK positioning and visual architecture.
2. **Multi-Provider Complexity** — Fragmented credentials, divergent schemas, and uncoordinated limits across direct provider integrations.
3. **Centralized Request Flow** — `Client → OpenAI-compatible API → Sentinel Gateway → Configured Provider` across built-in and SSRF-validated custom adapters.
4. **Core Capabilities** — Unified OpenAI-compatible ingress, multi-provider configs, deterministic routing policies, transient-only provider fallback, per-key rate limits & atomic `micro-USD` budget reservations, usage/observability endpoints, and defense-in-depth security & audit logging.
5. **Developer Control** — End-to-end `curl` call to `POST /v1/chat/completions`, gateway lifecycle transitions, response headers (`X-Request-ID`, `X-Sentinel-Provider`, `X-RateLimit-Remaining`), and fixed-precision `reconciled_cost_micro_usd` settlement.

> **Playing or Hosting the Video on GitHub:** GitHub READMEs do not natively play relative MP4 files via standard HTML `<video>` tags, and no public hosting URL is configured for this repository yet. Because `video-project/output/` is gitignored to keep binary media out of Git history, the rendered MP4 is not included in a fresh clone.
> - **Render & watch locally:** Run `cd video-project && npm run render` (requires Node.js, Python 3, and FFmpeg) to produce `video-project/output/llm-sentinel-gateway-launch.mp4`, or open the interactive local preview via `cd video-project && npm run dev`.
> - **Host on GitHub (recommended before publishing):** Either drag-and-drop `llm-sentinel-gateway-launch.mp4` into a GitHub Issue/PR editor and paste the generated `https://github.com/user-attachments/assets/...` URL into this section for native inline playback, or attach the MP4 to a **GitHub Release** and wrap the poster image above in a link to that release asset URL.
>
> **Run the live-process terminal verification locally (zero paid provider spend):**
> ```bash
> uv run python scripts/verify_e2e_terminal.py
> ```

---

## The Problem & Solution

Teams calling multiple LLM APIs directly from application code quickly hit the same operational hazards:

| Direct Provider Calls | With LLM Sentinel Gateway |
| --- | --- |
| Provider API keys scattered across app servers and `.env` files | **BYOK isolation:** apps only hold scoped `sgw_...` keys; provider credentials stay in mounted secrets, gateway env, AWS IAM, or an opt-in AES-256-GCM vault |
| Concurrent request spikes silently blow past spending budgets | **Atomic pre-dispatch admission:** SQLite `BEGIN IMMEDIATE` transactions reserve conservative integer `micro-USD` estimates *before* any provider is called |
| Floating-point cost math drifts and missing usage looks like `$0` | **Fixed-precision accounting:** `1 USD = 1,000,000 micro-USD`, immutable versioned pricing, and conservative `unknown_outcome` holds on timeouts or missing usage |
| Every provider has a different SDK, header set, and error schema | **One OpenAI-compatible ingress:** `POST /v1/chat/completions` (sync & SSE) and `GET /v1/models` with deliberate per-provider translation and normalized errors |
| Ad-hoc retry loops retry auth errors or silently escalate costs | **Deterministic provider-level fallback:** explicit ordered targets, bounded retries on transient errors only, no automatic model substitution, and cost-increase protection |

---

## Key Features

- **Unified OpenAI-Compatible API:** Drop-in `POST /v1/chat/completions` (sync and SSE streaming with client-disconnect accounting) and `GET /v1/models` across six provider categories.
- **Fixed-Precision Integer Accounting:** All cost calculations use exact integer `micro-USD` with conservative ceiling rounding and immutable versioned pricing snapshots (`pricing_versions`).
- **Multi-Scope Atomic Budgets:** Enforce `global`, `user`, and `api_key` caps across `daily`, `monthly`, and `per_request` windows with IANA timezone resets and idempotent settlement.
- **Deterministic Routing & Safe Fallback:** Configure explicit target chains (`POST /v1/admin/routing-policies`). Retries and fallback run only on classified transient failures (`429`, `503`, `529`, pre-dispatch connect timeouts) and **never** bypass `402` budget denials, `401` auth errors, `400` capability errors, or API-key `allowed_models`.
- **Single-Instance Rate & Concurrency Controls:** Per-key sliding-window RPM limits and in-flight concurrency leases with `X-RateLimit-*`, `X-Concurrency-*`, and `Retry-After` headers.
- **BYOK Credential Architecture:** Default external resolution (mounted secret files, `os.environ`, AWS IAM default chain) plus an opt-in AES-256-GCM encrypted SQLite vault with AAD row binding, external master keys, and versioned key rotation.
- **SSRF & DNS-Rebinding Hardening:** Hardcoded HTTPS allowlists for all five built-in providers; DNS validation, IP-pinned outbound URLs (`Host` + TLS `sni_hostname`), redirect blocking (`follow_redirects=False`), unconditional cloud metadata blocking, and triple-gated local HTTP opt-in for custom providers.
- **Operational Visibility:** `/health`, `/ready`, redacted `structlog` JSON logs (prompts & secrets scrubbed by default), immutable audit trail (`/v1/admin/audit-events`), JSON/Prometheus metrics (`/v1/admin/metrics`), and opt-in redacted OpenTelemetry spans.

---

## Supported Providers

| Provider | Key | Upstream API | Auth Model | Streaming (SSE) | Automated Verification | Live Cloud Status |
| --- | --- | --- | --- | --- | --- | --- |
| **Google Gemini** | `gemini` | Gemini Developer API (`v1beta`) | `x-goog-api-key` | Supported | Contract + loopback TCP mock | Opt-in manual smoke |
| **OpenRouter** | `openrouter` | `/api/v1/chat/completions` | Bearer + attribution | Supported | Contract + loopback TCP mock | Opt-in manual smoke |
| **AWS Bedrock** | `bedrock` | `Converse` / `ConverseStream` (`boto3`) | AWS IAM chain or vault | Supported | Deterministic `boto3` doubles | Opt-in manual smoke |
| **OpenAI** | `openai` | `/v1/chat/completions` & `/v1/models` | Bearer (+ optional Org/Project) | Supported (`include_usage`) | Contract + loopback TCP mock | Opt-in manual smoke |
| **Anthropic** | `anthropic` | `/v1/messages` & `/v1/models` *(translated)* | `x-api-key` + `anthropic-version` | Supported (typed SSE + cache) | Contract + loopback TCP mock | Opt-in manual smoke |
| **Custom OpenAI-Compatible** | `<custom-id>` | Admin-registered `/v1/chat/completions` | Optional or required Bearer *(never plaintext in DB)* | Capability-gated | Real local HTTP + live Uvicorn E2E | Operator-dependent |

<details>
<summary><strong>View all 20 default built-in model IDs &amp; capability notes</strong></summary>

- **Google Gemini (`gemini`):** `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-2.0-flash`
- **OpenRouter (`openrouter`):** `openai/gpt-4o-mini`, `anthropic/claude-3.5-sonnet`, `google/gemini-2.5-flash`, `meta-llama/llama-3.3-70b-instruct`
- **AWS Bedrock (`bedrock`):** `anthropic.claude-3-5-sonnet-20241022-v2:0`, `anthropic.claude-3-5-haiku-20241022-v1:0`, `amazon.nova-pro-v1:0`, `amazon.nova-lite-v1:0`
- **OpenAI (`openai`):** `gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `gpt-4o-mini`, `o4-mini` *(reasoning: rejects custom `temperature`/`top_p`/`stop`)*, `o3-mini` *(reasoning)*
- **Anthropic (`anthropic`):** `claude-sonnet-4-20250514`, `claude-3-7-sonnet-20250219`, `claude-3-5-haiku-20241022` *(rejects `response_format` and simultaneous `temperature` + `top_p`)*
- **Custom OpenAI-Compatible:** Any model ID registered via `POST /v1/admin/custom-providers` (colon-safe, e.g., `local-ollama:qwen3:8b` or `my-provider:vendor/model:tag`).

See [Provider Setup Guide](docs/guides/PROVIDER_SETUP.md) for full details, credentials, and SSRF allowlist rules.

</details>

---

## Architecture

LLM Sentinel Gateway is a **single-instance modular monolith** (Python 3.12+, FastAPI, Pydantic Settings, SQLAlchemy 2.x, Alembic, SQLite) with strict dependency boundaries enforced by automated tests:

```mermaid
flowchart LR
    Client["App / SDK Client<br/>(Bearer sgw_...)"] --> MW["FastAPI Middleware<br/>Request ID · Body Cap"]
    MW --> Auth["Auth & Scopes<br/>HMAC-SHA256 Key Lookup"]
    Auth --> RL["Rate & Concurrency<br/>In-Memory RPM + Leases"]
    RL --> Route["Deterministic Router<br/>Direct Model or Policy Alias"]
    Route --> Budget["Pricing & Atomic Budget<br/>SQLite BEGIN IMMEDIATE<br/>(micro-USD Reservation)"]
    Budget -- "402 / 422 / 503<br/>(Fail Closed)" --> Client
    Budget --> Cred["BYOK Credentials<br/>External Env/Files/IAM<br/>or AES-256-GCM Vault"]
    Cred --> Adapters["Provider Adapters (6)<br/>Gemini · OpenRouter · Bedrock<br/>OpenAI · Anthropic · Custom (SSRF/IP-Pinned)"]
    Adapters --> Settle["Idempotent Settlement<br/>Usage Ledger · Audit · Metrics"]
    Settle --> Client
```

See [ARCHITECTURE.md](ARCHITECTURE.md) and Architecture Decision Records ([ADR-001](docs/adr/ADR-001-modular-monolith.md) through [ADR-005](docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md)) for sequence diagrams, database schema (11 tables across migrations `0001`–`0006`), and concurrency details.

---

## Quick Start

### Option A — Local Installation (`uv`, Python 3.12+)

```bash
# 1. Install locked dependencies
uv sync --frozen --dev

# 2. Copy .env.example and set strong random SENTINEL_ADMIN_API_KEY & SENTINEL_API_KEY_PEPPER
cp .env.example .env

# 3. Initialize SQLite database via Alembic migrations (0001 -> 0006)
mkdir -p data
uv run alembic upgrade head

# 4. Export at least one provider key in your shell and start the single-worker gateway
export OPENAI_API_KEY="your-key"
uv run sentinel-gateway
```

### Option B — Docker Compose (Non-Root, Read-Only Rootfs)

```bash
cp .env.example .env
# Populate SENTINEL_ADMIN_API_KEY, SENTINEL_API_KEY_PEPPER, and provider key(s) in .env
docker compose up --build -d
```

### Verify Health, Readiness & Swagger UI

```bash
curl -fsS http://127.0.0.1:8000/health && echo
curl -fsS http://127.0.0.1:8000/ready && echo
```

Open interactive OpenAPI docs at `http://127.0.0.1:8000/docs` *(enabled when `SENTINEL_ENV != production`)*.  
For full Linux/macOS/Windows PowerShell setup, bootstrapping users/keys/pricing/budgets, and sending your first request, see **[Getting Started](docs/guides/GETTING_STARTED.md)**.

---

## Developer Integrations

Point any OpenAI-compatible client at `http://127.0.0.1:8000/v1` with a gateway-issued `sgw_...` key (`max_retries=0` lets Sentinel own bounded retries and fallback):

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url=os.environ.get("SENTINEL_BASE_URL", "http://127.0.0.1:8000/v1"),
    api_key=os.environ["SENTINEL_API_KEY"],
    max_retries=0,
)

resp = client.chat.completions.create(
    model=os.environ.get("SENTINEL_MODEL", "openai:gpt-4.1-mini"),  # or "anthropic:claude-sonnet-4-20250514", "gemini:gemini-2.5-flash", "local-ollama:qwen3:8b", or a routing policy alias
    messages=[{"role": "user", "content": "Explain atomic budget reservations in one sentence."}],
    max_tokens=128,
)
print(resp.choices[0].message.content)
```

> **Endpoint Note:** Sentinel exposes OpenAI-compatible `POST /v1/chat/completions` and `GET /v1/models` only—not Anthropic's native `/v1/messages`. Call Anthropic models via `/v1/chat/completions` using `model: "anthropic:<model_id>"`; Sentinel handles translation internally.

| Runtime / Tool | Example File | Verification Status |
| --- | --- | --- |
| **Python (Official OpenAI SDK)** | [`examples/python_openai_sdk.py`](examples/python_openai_sdk.py) | Live-tested against local gateway (models, sync, SSE stream) |
| **Node.js (Official OpenAI SDK)** | [`examples/node_openai_sdk.mjs`](examples/node_openai_sdk.mjs) | Live-tested against local gateway (models, sync, SSE stream) |
| **Laravel / PHP (HTTP Client)** | [`examples/laravel_http_client.php`](examples/laravel_http_client.php) | Syntax-verified (`php -l`); drop-in Laravel service class |
| **cURL (Sync, SSE & Error Check)** | [`examples/curl_examples.sh`](examples/curl_examples.sh) | Live-tested against local gateway (models, sync, SSE stream) |
| **Admin Bootstrap Script** | [`examples/quickstart_curl.sh`](examples/quickstart_curl.sh) | Syntax-verified (`bash -n`); full user/key/pricing/budget setup |
| **Python (`httpx`, Zero Extra Deps)** | [`examples/openai_sdk_example.py`](examples/openai_sdk_example.py) | Verified with Ruff & repository `httpx` client |

Migrating an existing app with **Claude Code, Codex, Gemini CLI, or Cursor**? Copy the ready-made short or detailed prompts in **[AI Agent Integration Guide](docs/guides/AI_AGENT_INTEGRATION.md)**.

---

## Security & Explicit Limitations

LLM Sentinel Gateway is transparent about what it enforces and what it does **not** claim:

| Area | Implemented Behavior & Honest Boundary |
| --- | --- |
| **Routing & Fallback** | Deterministic administrator-configured provider/model chains only. **No automatic model substitution** and no AI-driven routing. |
| **Budget Controls** | Atomic gateway-side admission control (`BEGIN IMMEDIATE`, integer `micro-USD`). **Not a guaranteed upstream provider billing cap**—set provider-side billing alerts too ([Budget Accounting](docs/BUDGET_ACCOUNTING.md)). |
| **Deployment Topology** | **Single-instance, single-worker (`--workers 1`) SQLite only.** No Redis and no multi-instance horizontal coordination. |
| **Tool Calling & Multimodal** | **Tool/function calling responses (`tool_calls`) are not supported** (most providers reject `tools` with `400`; responses normalize text `content` only). Message `content` is string-only (no image/audio arrays). |
| **Security Posture** | Keyed HMAC-SHA256 client keys, isolated `X-Admin-Key`, optional AES-256-GCM vault, SSRF/DNS-rebinding controls, redacted logs/OTEL, `pip-audit` `0` CVEs. **No formal penetration test or security certification.** Terminate TLS and restrict `/v1/admin/*` before exposing beyond localhost. |
| **Provider Verification** | Automated tests and live-process E2E verification use controlled doubles and local mock HTTP servers. Live cloud verification requires opt-in `SENTINEL_RUN_LIVE_TESTS=1`. |

Full analysis: [Security & Limitations](docs/guides/SECURITY_AND_LIMITATIONS.md) · [THREAT_MODEL.md](THREAT_MODEL.md) · [SECURITY.md](SECURITY.md)

---

## Documentation

### Developer Guides (`docs/guides/`)
| Guide | Purpose |
| --- | --- |
| [Getting Started](docs/guides/GETTING_STARTED.md) | Prerequisites, `uv` & Docker Compose setup, migrations, admin bootstrap, and first request (Bash + PowerShell) |
| [Provider Setup](docs/guides/PROVIDER_SETUP.md) | Configuration, credentials, model IDs, streaming/usage, and limits for all 6 provider types |
| [Integration Guide](docs/guides/INTEGRATION_GUIDE.md) | Python, Node.js, Laravel/PHP, and cURL examples; Chat Completions vs. Anthropic Messages; error handling |
| [AI Agent Integration](docs/guides/AI_AGENT_INTEGRATION.md) | Reusable short & detailed prompts for coding agents migrating existing repositories |
| [API Reference](docs/guides/API_REFERENCE.md) | All 29 verified operational, inference, and administrative endpoints, schemas, and error codes |
| [Configuration Reference](docs/guides/CONFIGURATION.md) | All 35 `SENTINEL_*` settings, startup invariants, and `.env` vs. `os.environ` credential rules |
| [Troubleshooting & Operations](docs/guides/TROUBLESHOOTING.md) | Common setup/runtime fixes, single-worker rule, online WAL-safe SQLite backups, and upgrades |
| [Security & Limitations](docs/guides/SECURITY_AND_LIMITATIONS.md) | Concise summary of security controls and explicit architectural/compatibility limits |

### Architecture, Security & Verification Reference
- [ARCHITECTURE.md](ARCHITECTURE.md) — Module boundaries, provider registry, lifecycle sequence, and SQLite schema
- [docs/BUDGET_ACCOUNTING.md](docs/BUDGET_ACCOUNTING.md) — Fixed-precision `micro-USD` math, reservations, settlement, and `unknown_outcome` holds
- [docs/security/CREDENTIAL_VAULT_GUIDE.md](docs/security/CREDENTIAL_VAULT_GUIDE.md) — External credentials vs. opt-in AES-256-GCM vault setup & key rotation
- [docs/VERIFICATION_MATRIX.md](docs/VERIFICATION_MATRIX.md) — 13-area terminal verification matrix, exact commands, evidence, and resolved defects
- [docs/MAINTAINER_WALKTHROUGH.md](docs/MAINTAINER_WALKTHROUGH.md) — Deep-dive walkthrough across critical code paths
- [docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md](docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md) — ADRs `001`–`005`
- [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) · [ROADMAP.md](ROADMAP.md) · [CHANGELOG.md](CHANGELOG.md)

---

## Contributing & License

Contributions are welcome. Before opening a pull request, read [CONTRIBUTING.md](CONTRIBUTING.md) and run all CI quality gates locally:

```bash
uv run ruff format --check src tests migrations scripts
uv run ruff check src tests migrations scripts
uv run pyright
uv run pip-audit --desc --skip-editable
uv run pytest -m "not live" --cov=sentinel --cov-report=term-missing
```

Please report suspected security vulnerabilities privately following [SECURITY.md](SECURITY.md).

Licensed under the **[Apache License, Version 2.0](LICENSE)**.
