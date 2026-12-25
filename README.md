# FOR DEVELOPERS & VIBE CODERS

# Your LLM Gateway. Ready to Run.

Stop building and maintaining your own LLM infrastructure. Deploy a self-hosted gateway that gives your applications one consistent interface to multiple LLM providers.

- OpenAI and Anthropic API compatibility
- Multiple LLM providers through one gateway
- Bring your own API keys (BYOK)
- Budget controls and rate limiting
- Provider fallback
- Security-focused credential handling

<div align="center">

<img src="docs/assets/hero-banner.svg" alt="LLM Sentinel Gateway — Self-Hosted BYOK Multi-Provider LLM Gateway" width="100%" />

<br />

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
  <a href="https://github.com/Rizvee355/llm-sentinel-gateway/releases"><img src="https://img.shields.io/badge/Release-v0.2.1-0ea5e9" alt="Release v0.2.1" /></a>
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/FastAPI-Modular%20Monolith-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-WAL%20%2B%20BEGIN%20IMMEDIATE-003B57?logo=sqlite&logoColor=white" alt="SQLite WAL" />
  <a href="docs/VERIFICATION_MATRIX.md"><img src="https://img.shields.io/badge/Tests-71%20passing%20(non--live)-10b981" alt="71 non-live tests passing" /></a>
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
  <a href="#how-it-compares">Comparisons</a> &nbsp;&bull;&nbsp;
  <a href="#faq">FAQ</a> &nbsp;&bull;&nbsp;
  <a href="#security--explicit-limitations">Security &amp; Limits</a> &nbsp;&bull;&nbsp;
  <a href="#documentation">Docs</a>
</p>

</div>

---

> **Current Status (`v0.2.1` — Early-Stage Open-Source Release):** All core modules, six provider integrations, OpenAI `/v1/chat/completions` + native Anthropic `/v1/messages` ingress, `tool_calls` normalization, 71 automated non-live tests, live-process terminal E2E verification, standalone wheel packaging, and hardened non-root Docker builds are verified locally ([Verification Matrix](docs/VERIFICATION_MATRIX.md)). Paid live cloud provider smoke tests remain opt-in (`SENTINEL_RUN_LIVE_TESTS=1`). This is an early-stage single-instance SQLite release and has not undergone a third-party penetration test.

---

## Demo Video

<div align="center">
  <a href="https://github.com/user-attachments/assets/d1f3b18c-0f04-40da-9026-dc85f2e44a69">
    <img src="docs/assets/demo-video-placeholder.svg" alt="Watch the LLM Sentinel Gateway product demo" width="88%" />
  </a>
  <br />
  <sub><strong>▶ Watch Product Introduction Video (68 seconds · 1920×1080)</strong></sub>
</div>

<br />

The 68-second architectural introduction covers:

1. **Identity & Control Plane** — Self-hosted BYOK positioning and visual architecture.
2. **Multi-Provider Complexity** — Fragmented credentials, divergent schemas, and uncoordinated limits across direct provider integrations.
3. **Centralized Request Flow** — `Client → OpenAI/Anthropic API → Sentinel Gateway → Configured Provider` across built-in and SSRF-validated custom adapters.
4. **Core Capabilities** — Unified ingress, multi-provider configs, deterministic routing policies, transient-only provider fallback, per-key rate limits & atomic `micro-USD` budget reservations, usage/observability endpoints, and defense-in-depth security & audit logging.
5. **Developer Control** — End-to-end `curl` call, gateway lifecycle transitions, response headers (`X-Request-ID`, `X-Sentinel-Provider`, `X-RateLimit-Remaining`), and fixed-precision `reconciled_cost_micro_usd` settlement.

> <a href="https://github.com/user-attachments/assets/d1f3b18c-0f04-40da-9026-dc85f2e44a69">
>   **▶ Watch the 68-second LLM Sentinel Gateway product demo**
> </a>
> The video is hosted on GitHub and plays without cloning the repository. The reproducible HyperFrames media source is preserved on the dedicated [`media/demo-video`](https://github.com/Rizvee355/llm-sentinel-gateway/tree/media/demo-video/video-project) branch so `main` stays a lean Python/SQL/Docker codebase.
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
| Every provider has a different SDK, header set, and error schema | **Dual developer ingress:** OpenAI `POST /v1/chat/completions` + Anthropic `POST /v1/messages` (sync & SSE) + `GET /v1/models` with normalized errors and `tool_calls` support |
| Ad-hoc retry loops retry auth errors or silently escalate costs | **Deterministic provider-level fallback:** explicit ordered targets, bounded retries on transient errors only, no automatic model substitution, and cost-increase protection |

---

## Key Features

- **Dual Inference Ingress (`v0.2.0`):**
  - OpenAI-compatible `POST /v1/chat/completions` (sync and SSE streaming, `tools`/`tool_choice`/`tool_calls`, `role="tool"`, text content block arrays) and `GET /v1/models`.
  - Native Anthropic Messages compatible `POST /v1/messages` (`x-api-key` or `Authorization: Bearer`, `system`, `tools`/`tool_use`/`tool_result`, sync and typed Anthropic SSE events, Anthropic error envelopes) routed through the exact same auth, budget, and audit pipeline.
- **Fixed-Precision Integer Accounting:** All cost calculations use exact integer `micro-USD` with conservative ceiling rounding, tool-schema preflight token inclusion, and immutable versioned pricing snapshots (`pricing_versions`).
- **Multi-Scope Atomic Budgets:** Enforce `global`, `user`, and `api_key` caps across `daily`, `monthly`, and `per_request` windows with IANA timezone resets, idempotent settlement, and conservative `unknown_outcome` holds on post-dispatch timeouts or client disconnects.
- **Deterministic Routing & Safe Fallback:** Configure explicit target chains (`POST /v1/admin/routing-policies`). Retries and fallback run only on classified transient failures (`429`, `503`, `529`, pre-dispatch connect timeouts) and **never** bypass `402` budget denials, `401` auth errors, `400` capability errors, or API-key `allowed_models`.
- **Single-Instance Rate & Concurrency Controls:** Per-key sliding-window RPM limits and in-flight concurrency leases with `X-RateLimit-*`, `X-Concurrency-*`, and `Retry-After` headers.
- **BYOK Credential Architecture:** Default external resolution (mounted secret files, `os.environ`, AWS IAM default chain) plus an opt-in AES-256-GCM encrypted SQLite vault with AAD row binding, external master keys, and versioned key rotation.
- **SSRF & DNS-Rebinding Hardening:** Hardcoded HTTPS allowlists for all five built-in providers; DNS validation, IP-pinned outbound URLs (`Host` + TLS `sni_hostname`), redirect blocking (`follow_redirects=False`), unconditional cloud metadata blocking, and triple-gated local HTTP opt-in for custom providers.
- **Operational Visibility:** `/health`, `/ready`, redacted `structlog` JSON logs (prompts & secrets scrubbed by default), immutable audit trail (`/v1/admin/audit-events`), JSON/Prometheus metrics (`/v1/admin/metrics`), and opt-in redacted OpenTelemetry spans.

---

## Supported Providers

| Provider | Key | Upstream API | Auth Model | Streaming (SSE) | Tool Calling (`tool_calls`) | Automated Verification | Live Cloud Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Google Gemini** | `gemini` | Gemini Developer API (`v1beta`) | `x-goog-api-key` | Supported | Rejected (`400`) | Contract + loopback TCP mock | Opt-in manual smoke |
| **OpenRouter** | `openrouter` | `/api/v1/chat/completions` | Bearer + attribution | Supported | Supported (sync & SSE) | Contract + loopback TCP mock | Opt-in manual smoke |
| **AWS Bedrock** | `bedrock` | `Converse` / `ConverseStream` (`boto3`) | AWS IAM chain or vault | Supported | Rejected (`400`) | Deterministic `boto3` doubles | Opt-in manual smoke |
| **OpenAI** | `openai` | `/v1/chat/completions` & `/v1/models` | Bearer (+ optional Org/Project) | Supported (`include_usage`) | Supported on chat models; rejected on `o3-mini`/`o4-mini` | Contract + loopback TCP mock | Opt-in manual smoke |
| **Anthropic** | `anthropic` | `/v1/messages` & `/v1/models` *(translated)* | `x-api-key` + `anthropic-version` | Supported (typed SSE + cache) | Supported (translated `tool_use` / `tool_result`) | Contract + loopback TCP mock | Opt-in manual smoke |
| **Custom OpenAI-Compatible** | `<custom-id>` | Admin-registered `/v1/chat/completions` | Optional or required Bearer *(never plaintext in DB)* | Capability-gated | Capability-gated (`supports_tools=true`) | Real local HTTP + live Uvicorn E2E | Operator-dependent |

<details>
<summary><strong>View all 20 default built-in model IDs &amp; capability notes</strong></summary>

- **Google Gemini (`gemini`):** `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-2.0-flash`
- **OpenRouter (`openrouter`):** `openai/gpt-4o-mini`, `anthropic/claude-3.5-sonnet`, `google/gemini-2.5-flash`, `meta-llama/llama-3.3-70b-instruct`
- **AWS Bedrock (`bedrock`):** `anthropic.claude-3-5-sonnet-20241022-v2:0`, `anthropic.claude-3-5-haiku-20241022-v1:0`, `amazon.nova-pro-v1:0`, `amazon.nova-lite-v1:0`
- **OpenAI (`openai`):** `gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `gpt-4o-mini` *(tools + structured output)*; `o4-mini`, `o3-mini` *(reasoning: rejects custom `temperature`/`top_p`/`stop`/`tools`)*
- **Anthropic (`anthropic`):** `claude-sonnet-4-20250514`, `claude-3-7-sonnet-20250219`, `claude-3-5-haiku-20241022` *(tools translated via `tool_use`/`tool_result`; rejects `response_format` and simultaneous `temperature` + `top_p`)*
- **Custom OpenAI-Compatible:** Any model ID registered via `POST /v1/admin/custom-providers` (colon-safe, e.g., `local-ollama:qwen3:8b` or `my-provider:vendor/model:tag`).

See [Provider Setup Guide](docs/guides/PROVIDER_SETUP.md) for full details, credentials, and SSRF allowlist rules.

</details>

---

## Architecture

LLM Sentinel Gateway is a **single-instance modular monolith** (Python 3.12+, FastAPI, Pydantic Settings, SQLAlchemy 2.x, Alembic, SQLite) with strict dependency boundaries enforced by automated tests:

```mermaid
flowchart LR
    Client["App / SDK Client<br/>(/v1/chat/completions or /v1/messages)"] --> MW["FastAPI Middleware<br/>Request ID · Body Cap"]
    MW --> Auth["Auth & Scopes<br/>HMAC-SHA256 Key Lookup<br/>(Bearer or x-api-key)"]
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

### Option A — Local Installation from Source (`uv`, Python 3.12+)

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

### Option B — Standalone Package CLI (Wheel / sdist)

When installed from a built wheel (`uv build` or published PyPI package) outside the Git repository, database migrations are bundled inside the package:

```bash
sentinel-gateway migrate
sentinel-gateway
```

### Option C — Docker Compose or Container Image (Non-Root, Read-Only Rootfs)

```bash
cp .env.example .env
# Populate SENTINEL_ADMIN_API_KEY, SENTINEL_API_KEY_PEPPER, and provider key(s) in .env
docker compose up --build -d
```

Or run a published GHCR image directly (single-instance SQLite volume mounted at `/data`):

```bash
docker run --rm -p 127.0.0.1:8000:8000 \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:size=64m,noexec,nosuid \
  -v sentinel_data:/data \
  --env-file .env \
  ghcr.io/rizvee355/llm-sentinel-gateway:0.2.1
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

### OpenAI SDK (`POST /v1/chat/completions`)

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
    model=os.environ.get("SENTINEL_MODEL", "openai:gpt-4.1-mini"),
    messages=[{"role": "user", "content": "Explain atomic budget reservations in one sentence."}],
    max_tokens=128,
)
print(resp.choices[0].message.content)
```

### Native Anthropic Messages API (`POST /v1/messages`)

Clients expecting Anthropic's `/v1/messages` schema (including `x-api-key` authentication, `system` blocks, `tools`, `tool_use`/`tool_result`, and typed Anthropic SSE streaming) can target `http://127.0.0.1:8000` directly:

```bash
curl -fsS http://127.0.0.1:8000/v1/messages \
  -H "x-api-key: $SENTINEL_API_KEY" \
  -H "anthropic-version: 2023-06-01" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "anthropic:claude-sonnet-4-20250514",
    "max_tokens": 128,
    "messages": [{"role": "user", "content": "Confirm you received this via /v1/messages."}]
  }'
```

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

## How It Compares

*Comparison verified against primary project repositories and documentation as of December 2026. Choose the tool that fits your deployment scale and ecosystem requirements.*

| Gateway | Runtime & Required Infra | License Model | Client Ingress & Ecosystem | Budget, Routing & Security Focus | When to Choose It |
| --- | --- | --- | --- | --- | --- |
| **LLM Sentinel Gateway** | Python (FastAPI) + single-file SQLite WAL (`--workers 1`) | **100% Apache-2.0** (budgets, audit logs, AES-256-GCM vault all OSS) | OpenAI `/v1/chat/completions` + Anthropic `/v1/messages`; 5 built-in + custom OpenAI-compatible; text + `tool_calls` (no multimodal, no web UI) | Atomic pre-dispatch integer `micro-USD` reservations, `unknown_outcome` holds, IP-pinned SSRF guard, opt-in encrypted vault | Solo builders, homelabs, and small teams wanting zero-infra strict pre-dispatch spend admission and full OSS security without Postgres/Redis. |
| **LiteLLM Proxy** | Python (with Rust components); PostgreSQL required for virtual keys & spend | MIT core + separate commercial `enterprise/` license | OpenAI, Anthropic `/v1/messages`, MCP gateway, 100+ providers, multimodal, web admin UI | Broad ecosystem, virtual keys, budgets, guardrails, and enterprise SSO/audit features | Teams needing 100+ providers, multimodal breadth, web UI, and established integrations (and willing to run Postgres). |
| **Bifrost (Maxim AI)** | Go binary / Docker | Apache-2.0 core + commercial Enterprise tier | OpenAI, Anthropic, Google GenAI, MCP gateway, 20+ providers, semantic caching | High-throughput Go proxy; OSS virtual keys/budgets, Enterprise clustering/RBAC/audit | High-RPS production teams prioritizing low-latency Go runtime and native MCP routing. |
| **Portkey Gateway** | TypeScript / Node.js / edge | MIT OSS gateway (`Portkey-AI/gateway`); hosted control plane acquired by Palo Alto Networks (May 2026, Prisma AIRS) | OpenAI & Anthropic APIs, multimodal, 250+ providers, 40+ guardrails, MCP gateway | Inline guardrails, retries/fallbacks, load balancing; full dashboards/governance live on hosted/enterprise plane | Teams prioritizing inline guardrail libraries or already standardizing on Palo Alto Prisma AIRS. |
| **agentgateway** | Rust single binary | 100% Apache-2.0 (Linux Foundation / Agentic AI Foundation) | OpenAI, Anthropic, MCP multiplexing, A2A agent-to-agent traffic | Agentic data plane with tool-level RBAC and OTLP telemetry | Platform teams governing LLM + MCP + agent-to-agent traffic in a compiled Rust proxy. |
| **Langfuse AI Gateway** | Container paired with Langfuse | Open source (public beta, late 2026) + paid cloud/enterprise options | Native untranslated OpenAI & Anthropic APIs | Every call becomes a native Langfuse observability trace; fallbacks still on roadmap | Teams already running Langfuse who want native tracing with zero request translation. |

*(Note: TensorZero's repository was archived read-only by its maintainers in June 2026 and is therefore omitted from active alternatives above.)*

---

## FAQ

### How does LLM Sentinel Gateway compare to LiteLLM or Bifrost?
LiteLLM (100+ providers, web UI, Postgres-backed proxy) and Bifrost (high-throughput Go + MCP) cover much broader provider catalogs and multi-replica scale. LLM Sentinel Gateway targets a narrower niche: a single-file SQLite modular monolith under 100% Apache-2.0 where atomic `BEGIN IMMEDIATE` `micro-USD` pre-dispatch reservations, `unknown_outcome` timeout/disconnect holds, IP-pinned SSRF defenses, audit trails, and optional AES-256-GCM vaulting work with zero external databases, caches, or enterprise paywalls.

### Does it support native Anthropic `/v1/messages` and tool/function calling?
Yes, starting in `v0.2.0`. Sentinel exposes both `POST /v1/chat/completions` and `POST /v1/messages` (`x-api-key` or `Authorization: Bearer`), and normalizes `tools`, `tool_choice`, `tool_calls`/`tool_use`, and `tool_result` (sync and SSE streaming) across `openai` (non-reasoning chat models), `anthropic`, `openrouter`, and `custom` providers with `supports_tools=true`. `gemini`, `bedrock`, and OpenAI reasoning models (`o3-mini`, `o4-mini`) explicitly reject `tools` with `400` rather than silently ignoring them. Complex agent-specific beta extensions (such as untested Claude Code server-side tools or extended thinking block round-trips) are not claimed as certified.

### Does it support multimodal images, audio, or PDFs?
No. Text-only content block arrays (`[{"type": "text", "text": "..."}]`) are accepted and normalized, but non-text media blocks (`image_url`, `image`, `input_audio`, `document`) are explicitly rejected with `400 multimodal_unsupported`. Pre-dispatch integer `micro-USD` reservations require modality-specific tokenizers/pricing tables that are not yet implemented.

### Are gateway budgets a hard guarantee against upstream provider billing?
No. Gateway budgets provide atomic pre-dispatch admission control and idempotent reconciliation inside Sentinel, but pre-flight input token counts are conservative character heuristics and provider pricing can change. Always configure spending limits and billing alerts directly in each upstream provider's console as a second line of defense ([Budget Accounting](docs/BUDGET_ACCOUNTING.md)).

### Can I run multiple replicas or share SQLite across multiple Uvicorn workers?
No. Sentinel is designed strictly for single-instance, single-worker (`--workers 1`) deployment because SQLite is single-writer and sliding-window RPM/concurrency leases live in process memory (no Redis).

### How are provider API keys stored and protected?
By default (`SENTINEL_CREDENTIAL_MODE=external`), provider API keys never touch SQLite—they are resolved from mounted secret files, gateway environment variables, or the AWS IAM credential chain. If you opt into `SENTINEL_CREDENTIAL_MODE=vault`, keys are encrypted at rest with AES-256-GCM bound to row-level AAD using an external master key (`SENTINEL_VAULT_MASTER_KEYS_JSON`) that is never stored in the database.

### Can I connect local Ollama, vLLM, or custom OpenAI-compatible servers safely?
Yes, via `POST /v1/admin/custom-providers`. By default, custom providers require HTTPS and block private/loopback networks and HTTP redirects while pinning outbound TCP connections to validated DNS IPs (`Host` + TLS `sni_hostname`). Connecting to local `http://127.0.0.1:11434/v1` (e.g., Ollama) requires explicit opt-in via `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true`, allowlisting the host/CIDR (`SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS`, `SENTINEL_TRUSTED_PRIVATE_PROVIDER_CIDRS`), and setting `allow_insecure_http=true` / `allow_private_network=true` on the provider registration.

---

## Security & Explicit Limitations

LLM Sentinel Gateway is transparent about what it enforces and what it does **not** claim:

| Area | Implemented Behavior & Honest Boundary |
| --- | --- |
| **Routing & Fallback** | Deterministic administrator-configured provider/model chains only. **No automatic model substitution** and no AI-driven routing. |
| **Budget Controls** | Atomic gateway-side admission control (`BEGIN IMMEDIATE`, integer `micro-USD`). **Not a guaranteed upstream provider billing cap**—set provider-side billing alerts too ([Budget Accounting](docs/BUDGET_ACCOUNTING.md)). |
| **Deployment Topology** | **Single-instance, single-worker (`--workers 1`) SQLite only.** No Redis and no multi-instance horizontal coordination. |
| **Tool Calling & Multimodal** | `tool_calls`/`tool_use` works on `openai` (chat models), `anthropic`, `openrouter`, and opt-in `custom` providers; `gemini`, `bedrock`, and reasoning models reject `tools` with `400`. **Multimodal media blocks (`image`, `image_url`, `audio`, `document`) are explicitly rejected (`400`).** |
| **Security Posture** | Keyed HMAC-SHA256 client keys, isolated `X-Admin-Key`, optional AES-256-GCM vault, SSRF/DNS-rebinding IP pinning, redacted logs/OTEL, `pip-audit` `0` CVEs. **No formal penetration test or security certification.** Terminate TLS and restrict `/v1/admin/*` before exposing beyond localhost. |
| **Provider Verification** | Automated tests and live-process E2E verification use controlled doubles and local mock HTTP servers. Live cloud verification requires opt-in `SENTINEL_RUN_LIVE_TESTS=1`. |

Full analysis: [Security & Limitations](docs/guides/SECURITY_AND_LIMITATIONS.md) · [THREAT_MODEL.md](THREAT_MODEL.md) · [SECURITY.md](SECURITY.md)

---

## Documentation

Browse the online documentation site at **[https://rizvee355.github.io/llm-sentinel-gateway/](https://rizvee355.github.io/llm-sentinel-gateway/)** or read directly in this repository:

### Developer Guides (`docs/guides/`)
| Guide | Purpose |
| --- | --- |
| [Getting Started](docs/guides/GETTING_STARTED.md) | Prerequisites, `uv`, wheel CLI & Docker setup, migrations, admin bootstrap, and first request (Bash + PowerShell) |
| [Provider Setup](docs/guides/PROVIDER_SETUP.md) | Configuration, credentials, model IDs, streaming, tool calling, and limits for all 6 provider types |
| [Integration Guide](docs/guides/INTEGRATION_GUIDE.md) | Python, Node.js, Laravel/PHP, and cURL examples; Chat Completions vs. `/v1/messages`; error handling |
| [AI Agent Integration](docs/guides/AI_AGENT_INTEGRATION.md) | Reusable short & detailed prompts for coding agents migrating existing repositories |
| [API Reference](docs/guides/API_REFERENCE.md) | All 30 verified operational, inference (`/v1/chat/completions`, `/v1/messages`, `/v1/models`), and administrative endpoints |
| [Configuration Reference](docs/guides/CONFIGURATION.md) | All 35 `SENTINEL_*` settings, startup invariants, and `.env` vs. `os.environ` credential rules |
| [Troubleshooting & Operations](docs/guides/TROUBLESHOOTING.md) | Common setup/runtime fixes, single-worker rule, online WAL-safe SQLite backups, and upgrades |
| [Security & Limitations](docs/guides/SECURITY_AND_LIMITATIONS.md) | Concise summary of security controls and explicit architectural/compatibility limits |

### Architecture, Security & Verification Reference
- [llms.txt](llms.txt) — Concise machine-readable project summary and canonical links for AI tools and answer engines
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
