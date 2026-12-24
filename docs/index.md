# LLM Sentinel Gateway

![LLM Sentinel Gateway](assets/hero-banner.svg)

**Self-hosted, BYOK multi-provider LLM gateway in Python (FastAPI + SQLite) with OpenAI `/v1/chat/completions` & Anthropic `/v1/messages` ingress, `tool_calls` normalization, atomic `micro-USD` pre-dispatch budget reservations, deterministic provider-level fallback, and 100% Apache-2.0 security controls.**

- **Current Release:** `v0.2.1` (early-stage single-instance SQLite release)
- **License:** [Apache-2.0](https://github.com/Rizvee355/llm-sentinel-gateway/blob/main/LICENSE)
- **Source Repository:** [github.com/Rizvee355/llm-sentinel-gateway](https://github.com/Rizvee355/llm-sentinel-gateway)
- **AI-Readable Index:** [llms.txt](https://raw.githubusercontent.com/Rizvee355/llm-sentinel-gateway/main/llms.txt)

---

## Core Capabilities

- **Dual Inference Ingress:** OpenAI-compatible `POST /v1/chat/completions` and `GET /v1/models` plus native Anthropic-compatible `POST /v1/messages` (`x-api-key` or `Authorization: Bearer`), supporting sync and SSE streaming.
- **Tool Calling Normalization:** `tools`, `tool_choice`, `tool_calls`/`tool_use`, and `tool_result` across OpenAI (non-reasoning chat models), Anthropic, OpenRouter, and opt-in Custom OpenAI-Compatible providers.
- **Six Provider Integrations:** Google Gemini, OpenRouter, AWS Bedrock, OpenAI, Anthropic, and admin-configured Custom OpenAI-Compatible servers (e.g., local Ollama/vLLM or remote endpoints) with per-request DNS validation and IP-pinned SSRF protection.
- **Atomic `micro-USD` Budget Admission:** Exact integer accounting (`1 USD = 1,000,000 micro-USD`), versioned pricing snapshots (unknown pricing fails closed with `422`), SQLite `BEGIN IMMEDIATE` pre-dispatch reservations across `global`, `user`, and `api_key` scopes, idempotent settlement, and conservative `unknown_outcome` holds on timeouts or stream disconnects.
- **BYOK Security Without Paywalls:** HMAC-SHA256 hashed client keys (`sgw_...`), isolated `X-Admin-Key`, default external credential resolution plus opt-in AES-256-GCM SQLite vault with AAD binding, and default secret/prompt redaction.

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
