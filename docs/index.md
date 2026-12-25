<section class="sentinel-hero" aria-label="LLM Sentinel Gateway overview">
  <p class="sentinel-hero__audience">FOR DEVELOPERS &amp; VIBE CODERS</p>
  <h1 class="sentinel-hero__headline">Your LLM Gateway. Ready to Run.</h1>
  <p class="sentinel-hero__description">Stop building and maintaining your own LLM infrastructure. Deploy a self-hosted gateway that gives your applications one consistent interface to multiple LLM providers.</p>
  <div class="sentinel-hero__banner">
    <img src="assets/hero-banner.svg" alt="LLM Sentinel Gateway" />
  </div>
</section>

- **Current Release:** `v0.2.1` (early-stage single-instance SQLite release)
- **License:** [Apache-2.0](https://github.com/Rizvee355/llm-sentinel-gateway/blob/main/LICENSE)
- **Source Repository:** [github.com/Rizvee355/llm-sentinel-gateway](https://github.com/Rizvee355/llm-sentinel-gateway)
- **AI-Readable Index:** [llms.txt](https://raw.githubusercontent.com/Rizvee355/llm-sentinel-gateway/main/llms.txt)

---

## Core Capabilities

- **OpenAI & Anthropic API Compatibility:** Expose OpenAI-compatible `POST /v1/chat/completions` and `GET /v1/models` alongside native Anthropic-compatible `POST /v1/messages` (`x-api-key` or `Authorization: Bearer`), with sync, SSE streaming, and normalized tool/function calling (`tools`, `tool_choice`, `tool_calls`/`tool_use`, `tool_result`) on supported providers.
- **Multiple LLM Providers Through One Gateway:** Route requests across Google Gemini, OpenRouter, AWS Bedrock, OpenAI, Anthropic, and admin-configured Custom OpenAI-Compatible servers (such as local Ollama or vLLM) with per-request DNS validation and IP-pinned SSRF protection.
- **Bring Your Own API Keys (BYOK) & Security-Focused Credential Handling:** Use your own provider credentials via default external resolution (mounted secret files, environment variables, AWS IAM) or the opt-in AES-256-GCM SQLite vault with AAD binding, backed by HMAC-SHA256 hashed `sgw_...` client keys, isolated `X-Admin-Key`, and default secret/prompt redaction.
- **Budget Controls & Rate Limiting:** Enforce exact integer `micro-USD` pre-dispatch budget reservations (`1 USD = 1,000,000 micro-USD`) across `global`, `user`, and `api_key` scopes using SQLite `BEGIN IMMEDIATE` transactions, versioned pricing snapshots (unknown pricing fails closed with `422`), and per-key sliding-window RPM and concurrency limits.
- **Deterministic Provider Fallback:** Define explicit routing policies with bounded retries and policy-preserving provider-level fallback on transient upstream failures—without hidden model substitution or opaque routing heuristics.

---

## Quick Navigation

| Start Here | What You Will Find |
| --- | --- |
| [Getting Started](guides/GETTING_STARTED.md) | `uv`, wheel CLI (`sentinel-gateway migrate`), Docker Compose, GHCR, and first request |
| [Provider Setup](guides/PROVIDER_SETUP.md) | Credentials, model IDs, tool calling, and SSRF allowlists for all 6 provider types |
| [Integration Guide](guides/INTEGRATION_GUIDE.md) | Python OpenAI SDK, Node.js OpenAI SDK, Laravel/PHP, cURL, and `/v1/messages` examples |
| [AI Agent Integration](guides/AI_AGENT_INTEGRATION.md) | Copy-paste prompts for coding agents migrating existing apps to Sentinel |
| [API Reference](guides/API_REFERENCE.md) | All 30 operational, inference, and administrative endpoints and error envelopes |
| [Configuration](guides/CONFIGURATION.md) | All 35 `SENTINEL_*` environment variables and startup invariants |
| [Security & Limitations](guides/SECURITY_AND_LIMITATIONS.md) | Security controls and explicit boundaries (single-worker SQLite, no multimodal, no upstream billing guarantee) |
| [Budget Accounting](BUDGET_ACCOUNTING.md) | Deep dive into integer `micro-USD` reservations, settlement, and `unknown_outcome` |
| [Releases & Roadmap](releases.md) | `v0.2.1` / `v0.2.0` / `v0.1.0` summary and future roadmap |
