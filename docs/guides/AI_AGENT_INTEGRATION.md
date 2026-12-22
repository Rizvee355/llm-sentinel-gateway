# AI Coding-Agent Integration Guide — LLM Sentinel Gateway

This page provides copy-pasteable prompts for **Claude Code**, **Codex**, **Gemini CLI**, **Cursor**, or other coding agents to migrate an existing application from direct LLM provider calls to **LLM Sentinel Gateway** safely and accurately.

Use the **Short Prompt** for small/single-service apps, or the **Detailed Prompt** for multi-module production repositories.

---

## Before You Run an Agent

1. Make sure LLM Sentinel Gateway is running locally or on an accessible internal URL (see [Getting Started](GETTING_STARTED.md)).
2. Issue a scoped gateway API key (`sgw_...`) for your application and register pricing/budgets for your target model(s).
3. Keep the gateway documentation available to the agent (either via a local path to this repo or by copying `docs/guides/INTEGRATION_GUIDE.md`, `docs/guides/API_REFERENCE.md`, and `docs/guides/PROVIDER_SETUP.md`).
4. **Never paste real API keys into the prompt** — instruct the agent to read `SENTINEL_BASE_URL`, `SENTINEL_API_KEY`, and `SENTINEL_MODEL` from environment variables.

---

## Option 1 — Short Prompt (Simple / Single-Service Projects)

```text
Migrate this application's supported LLM text-chat calls to route through LLM Sentinel Gateway instead of calling LLM provider APIs directly.

Gateway documentation to read first (treat as source of truth):
- <PATH_TO_GATEWAY_REPO>/docs/guides/INTEGRATION_GUIDE.md
- <PATH_TO_GATEWAY_REPO>/docs/guides/API_REFERENCE.md
- <PATH_TO_GATEWAY_REPO>/docs/guides/PROVIDER_SETUP.md

Instructions:
1. Inspect this repository and locate all direct LLM provider SDK/HTTP calls (OpenAI, Anthropic, Gemini, OpenRouter, AWS Bedrock, Ollama, or custom OpenAI-compatible clients).
2. Migrate ONLY calls supported by LLM Sentinel Gateway's OpenAI-compatible `POST /v1/chat/completions` endpoint (string-content chat messages, sync and SSE streaming).
   - Do NOT invent unsupported gateway features.
   - Sentinel does NOT expose a native Anthropic `/v1/messages` endpoint, does NOT return normalized `tool_calls`, and does NOT support multimodal content arrays, embeddings, or image/audio endpoints. Leave unsupported calls untouched and report them explicitly.
3. Preserve existing application behavior, response handling, and error handling. Set client SDK `max_retries=0` where supported so Sentinel owns deterministic retries and fallback.
4. Store `SENTINEL_BASE_URL`, `SENTINEL_API_KEY`, and `SENTINEL_MODEL` in environment variables (update `.env.example`, never hardcode real secrets or commit `.env`).
5. Do NOT modify LLM Sentinel Gateway's source code.
6. Verify normal requests and streaming (if used) using local tests/mocks, and run the application's existing test suite.
7. Report: (a) files changed, (b) env vars added, (c) calls migrated vs calls intentionally left unmigrated due to gateway limitations, and (d) exact test commands and results.
```

---

## Option 2 — Detailed Prompt (Complex / Multi-Module Applications)

```text
You are migrating an existing application to route its supported LLM calls through LLM Sentinel Gateway (a self-hosted, OpenAI-compatible BYOK gateway with atomic budget admission and deterministic routing).

### 1. Read Ground-Truth Gateway Documentation First
Before proposing or making any edits, read:
- <PATH_TO_GATEWAY_REPO>/docs/guides/INTEGRATION_GUIDE.md
- <PATH_TO_GATEWAY_REPO>/docs/guides/API_REFERENCE.md
- <PATH_TO_GATEWAY_REPO>/docs/guides/PROVIDER_SETUP.md
- <PATH_TO_GATEWAY_REPO>/docs/guides/SECURITY_AND_LIMITATIONS.md

Do NOT assume universal OpenAI/Anthropic SDK parity. Only rely on endpoints, headers, parameters, and response fields explicitly documented above.

### 2. Audit the Target Application (Read-Only Discovery First)
Inspect the codebase to build a complete inventory of every LLM call site:
- SDK imports and HTTP clients (`openai`, `@anthropic-ai/sdk`, `anthropic`, `google-genai`, `boto3` bedrock-runtime, OpenRouter HTTP calls, local Ollama/vLLM calls, Laravel `Http`, `fetch`/`axios`, `httpx`).
- Classify each call site as:
  - **Supported for migration:** Text-only chat completions (`system`/`user`/`assistant` string messages, non-streaming or SSE streaming, plus `response_format` ONLY if targeting OpenAI or a custom provider with `supports_structured_output=true`).
  - **Unsupported (DO NOT force-migrate):** Tool/function-calling workflows requiring `tool_calls` responses, multimodal/vision/file message arrays, embeddings, audio/image generation, batch APIs, or clients strictly tied to native Anthropic `/v1/messages` features with no safe translation.

### 3. Design & Migration Rules
- **Endpoint distinction:** Sentinel exposes ONLY `POST /v1/chat/completions` and `GET /v1/models`. If migrating an Anthropic SDK call that only uses text chat, replace it with an OpenAI-compatible client targeting `SENTINEL_BASE_URL` (`.../v1`) and model `"anthropic:<model_id>"` (or a configured routing policy alias). Do NOT point `@anthropic-ai/sdk` or Python `anthropic` directly at Sentinel's `/v1/messages`.
- **Model parameters:** Respect per-provider constraints documented in `PROVIDER_SETUP.md`:
  - OpenAI reasoning models (`o3-mini`, `o4-mini`) reject `temperature`, `top_p`, and `stop` (`400`).
  - Anthropic rejects `response_format` (`400`) and simultaneous `temperature` + `top_p` (`400`), and requires the first non-system message to be `user`.
- **Retry ownership:** Configure SDK clients with `max_retries=0` (`maxRetries: 0`) so Sentinel's deterministic routing/retry engine owns retries and avoids duplicate billing on ambiguous timeouts.
- **Error handling:** Handle Sentinel HTTP errors cleanly without blind retry loops:
  - `402 budget_exceeded`: fail gracefully to the caller; never retry or silently swap models.
  - `422 pricing_unavailable`: surface clear operator configuration error.
  - `429 rate_limit_exceeded`: honor `Retry-After`.
  - `400 capability_unsupported`: surface non-retryable parameter error.
  - Log `error.request_id` (never log prompts or API keys).
- **Secrets & config hygiene:**
  - Read `SENTINEL_BASE_URL` (e.g., `http://127.0.0.1:8000/v1`), `SENTINEL_API_KEY` (`sgw_...`), and `SENTINEL_MODEL` from environment variables.
  - Update `.env.example` and config schemas; never hardcode or print real keys; never remove provider keys still required by unmigrated call sites.
- **Scope discipline:**
  - Do NOT modify LLM Sentinel Gateway's source code unless I explicitly ask.
  - Keep changes minimal, modular, and strictly scoped to LLM client wiring, config, and tests.

### 4. Verification Requirements
1. Verify migrated standard (non-streaming) requests and SSE streaming requests (if the app uses streaming) against unit mocks or a local mock-backed Sentinel instance (do NOT make paid live provider calls without explicit approval).
2. Run the application's existing linters, typecheckers, and automated test suite; fix any regressions introduced by the migration.

### 5. Required Final Report
Summarize clearly:
- **Changed files** and key diffs.
- **Migrated call sites** (provider/model format used, streaming status).
- **Unmigrated call sites & limitations** (exact reason each was left untouched, e.g. requires `tool_calls` or multimodal input).
- **Environment variables** added/updated in `.env.example`.
- **Verification commands executed** and actual pass/fail results.
```
