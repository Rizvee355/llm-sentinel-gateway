# API Reference — LLM Sentinel Gateway

All responses include `X-Request-ID`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`.

---

## 1. Authentication Model

| Route Group | Header Required | Notes |
| --- | --- | --- |
| Operational (`/health`, `/ready`) | None | Safe minimal JSON; never exposes secrets, DSNs, or stack traces. |
| Public Inference (`/v1/models`, `/v1/chat/completions`) | `Authorization: Bearer sgw_<key>` | Scoped per key (`models:read`, `inference:chat`), optional `allowed_models` and expiry. |
| Public Anthropic Ingress (`/v1/messages`) | `x-api-key: sgw_<key>` or `Authorization: Bearer sgw_<key>` | Same `inference:chat` scope, allowlists, rate limits, budgets, and audit trail; returns Anthropic error envelopes. |
| Administrative (`/v1/admin/*`) | `X-Admin-Key: <SENTINEL_ADMIN_API_KEY>` | Strictly isolated from client keys; fails closed (`401`) if `SENTINEL_ADMIN_API_KEY` is unset. |

Interactive Swagger UI is served at `GET /docs` when `SENTINEL_ENV` is `development` or `test` (disabled when `production`). `/redoc` is disabled.

---

## 2. Standard Error Envelope & Status Codes

All OpenAI/admin/operational errors return a redacted JSON envelope (while `/v1/messages` returns Anthropic's `{"type": "error", "error": {"type": "...", "message": "...", "code": "..."}, "request_id": "..."}` envelope):

```json
{
  "error": {
    "message": "Request denied by api_key daily budget 'Dev Cap' (required 120 micro-USD, remaining 50 micro-USD)",
    "type": "budget_exceeded",
    "code": "budget_exceeded",
    "request_id": "req_9f3c..."
  }
}
```

| HTTP Status | Typical `code` | Meaning |
| --- | --- | --- |
| `400` | `invalid_request`, `capability_unsupported`, `multimodal_unsupported`, `invalid_model_id`, `max_tokens_exceeded` | Schema validation error, unsupported provider capability (e.g., `response_format` on Anthropic, `tools` on Gemini/Bedrock, multimodal blocks), or `max_tokens` above `SENTINEL_MAX_OUTPUT_TOKENS_CEILING`. |
| `401` | `authentication_failed` | Missing, malformed, unknown, revoked, or expired key; or missing/wrong `X-Admin-Key`. |
| `402` | `budget_exceeded` | Denied before provider dispatch; never triggers fallback. |
| `403` | `authorization_failed`, `model_not_allowed`, `policy_denied`, `security_error` | Insufficient scope, model outside key's `allowed_models`, or SSRF/policy violation. |
| `404` | `not_found`, `http_404` | Unknown route, model, provider, alias, user, key, or budget. |
| `409` | `conflict` | Duplicate resource (e.g., existing unique identifier). |
| `413` | `payload_too_large` | Request body exceeds `SENTINEL_MAX_REQUEST_BODY_BYTES`. |
| `422` | `pricing_unavailable` | No active versioned pricing configured for target `provider:model_id`. |
| `429` | `rate_limit_exceeded`, `provider_rate_limited` | Per-key RPM/concurrency ceiling reached (includes `Retry-After`) or upstream rate limit. |
| `502` | `provider_auth_failed`, `provider_error` | Upstream provider rejected credentials (`401`/`403`, never falls back) or returned bad gateway. |
| `503` | `budget_unverifiable`, `database_unavailable`, `provider_unavailable` | SQLite unavailable/unmigrated/locked (fail closed) or upstream unavailable (`503`/`529`). |
| `504` | `provider_timeout` | Pre-dispatch connect timeout or post-dispatch read timeout (post-dispatch holds reservation as `unknown_outcome`). |

---

## 3. Operational Endpoints

- **`GET /health`** → `200 {"status": "ok", "version": "0.2.1"}`
- **`GET /ready`** → `200 {"status": "ready", "version": "0.2.1", "checks": {"database": "ok"}}` or `503 {"status": "not_ready", ...}`

---

## 4. Public Inference Endpoints (`OpenAI` + `Anthropic Messages`)

Sentinel exposes **both** OpenAI-compatible inference (`GET /v1/models`, `POST /v1/chat/completions`) and Anthropic Messages API compatible inference (`POST /v1/messages`). Both run through the exact same authentication, rate-limiting, deterministic routing, pricing, atomic `BEGIN IMMEDIATE` budget reservation, and audit pipeline.

### `GET /v1/models`
- **Scope:** `models:read`
- **Response:** OpenAI-compatible list of active provider models (with `owned_by` set to provider ID and `sentinel_capabilities` metadata) plus active routing policy aliases (`owned_by: "sentinel-routing-policy"`), filtered by the key's `allowed_models`.

### `POST /v1/chat/completions`
- **Scope:** `inference:chat`
- **Request Schema (`ChatCompletionRequest`):**
  - `model` (`str`, required, 1–128 chars): `"provider:model_id"`, bare registered `"model_id"`, or routing policy alias.
  - `messages` (`list[OpenAIMessage]`, required, 1–256 items): each item has `role` (`"system" | "user" | "assistant" | "tool"`), `content` (`str`, text-only block array `[{"type": "text", "text": "..."}]`, or `null` when assistant `tool_calls` is present; non-text media blocks are rejected with `400 multimodal_unsupported`), optional `name`, `tool_call_id` (required for `role="tool"`), and `tool_calls`.
  - `max_tokens` (`int | None`, `>= 1`) / `max_completion_tokens` (`int | None`, `>= 1`): takes `max_completion_tokens` if set, else `max_tokens`, else `SENTINEL_DEFAULT_MAX_OUTPUT_TOKENS`; capped by `SENTINEL_MAX_OUTPUT_TOKENS_CEILING`.
  - `temperature` (`float | None`, `0.0..2.0`), `top_p` (`float | None`, `(0.0..1.0]`), `stop` (`str | list[str] | None`).
  - `stream` (`bool`, default `false`).
  - `response_format` (`dict | None`): supported on OpenAI models and custom providers with `supports_structured_output: true`; explicitly rejected (`400`) on Gemini, OpenRouter, Bedrock, and Anthropic.
  - `tools` (`list[dict] | None`) & `tool_choice` (`str | dict | None`): supported (sync & SSE `delta.tool_calls`) on OpenAI chat models (`gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `gpt-4o-mini`), Anthropic, OpenRouter, and custom providers with `supports_tools: true`; explicitly rejected (`400`) on Gemini, Bedrock, OpenAI reasoning models (`o3-mini`, `o4-mini`), and default custom providers.
  - `provider_extensions` (`dict`, default `{}`): provider-scoped pass-through extensions (e.g., `{"gemini": {"thinkingConfig": ...}}`, `{"anthropic": {"beta": "..."}}`, `{"openrouter": {"route": "..."}}`).

- **Response Headers:** `X-Request-ID`, `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`, `X-Concurrency-Limit`, `X-Concurrency-Active`, `X-Sentinel-Provider`, `X-Sentinel-Model`, `X-Sentinel-Reservation-ID`.

### `POST /v1/messages` *(Anthropic Messages API Compatible)*
- **Auth & Scope:** `x-api-key: sgw_<key>` or `Authorization: Bearer sgw_<key>` with scope `inference:chat` (accepts optional `anthropic-version` header).
- **Request Schema (`AnthropicMessagesRequest`):** `model`, `max_tokens` (required, `>= 1`), `messages` (`user`/`assistant` with string or `text`/`tool_use`/`tool_result` blocks — rejects `image`/`document` with `400 multimodal_unsupported`), optional `system` (string or `text` blocks), `temperature`, `top_p`, `top_k`, `stop_sequences`, `stream`, `tools` (custom `{name, description, input_schema}`), `tool_choice`, `metadata`.
- **Response (`200 application/json` or `text/event-stream`):** Returns canonical Anthropic `{"id": "msg_...", "type": "message", "role": "assistant", "content": [...], "stop_reason": "end_turn" | "tool_use" | "max_tokens", "usage": {"input_tokens": ..., "output_tokens": ...}, "sentinel": {...}}`, or typed Anthropic SSE (`message_start`, `content_block_start`, `content_block_delta` (`text_delta` / `input_json_delta`), `content_block_stop`, `message_delta`, `message_stop`).

- **Non-Streaming `/v1/chat/completions` Response (`200 application/json`):**
```json
{
  "id": "chatcmpl-...",
  "object": "chat.completion",
  "created": 1766400000,
  "model": "gpt-4.1-mini",
  "choices": [
    {
      "index": 0,
      "message": {"role": "assistant", "content": "pong"},
      "finish_reason": "stop"
    }
  ],
  "usage": {
    "prompt_tokens": 12,
    "completion_tokens": 2,
    "total_tokens": 14
  },
  "sentinel": {
    "provider": "openai",
    "reservation_id": "res_...",
    "pricing_version_id": "...",
    "reconciled_cost_micro_usd": 8,
    "billing_certainty": "reconciled",
    "fallback_used": false
  }
}
```
*(When Anthropic or OpenAI reports cached or reasoning tokens, `usage` also includes `cache_creation_input_tokens`, `cache_read_input_tokens`, or `reasoning_tokens`.)*

- **Streaming Response (`200 text/event-stream` when `"stream": true`):**
  Emits OpenAI-compatible `data: {"id":...,"object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"..."},"finish_reason":null}]}\n\n` frames followed by `data: [DONE]\n\n`. If a client disconnects mid-stream, the upstream stream is closed and the reservation is conservatively held as `unknown_outcome`.

---

## 5. Administrative Endpoints (`X-Admin-Key`)

### Users & API Keys
| Method & Path | Request Body / Query Params | Description |
| --- | --- | --- |
| `POST /v1/admin/users` | `{"name": str, "email": str \| null}` | Create a gateway user (`201`). |
| `GET /v1/admin/users` | — | List gateway users. |
| `POST /v1/admin/api-keys` | `{"user_id": str, "name": str, "scopes": list[str]?, "allowed_models": list[str]?, "rate_limit_rpm": int?, "max_concurrency": int?, "expires_at": datetime?}` | Issue scoped client API key (`201`). Raw `api_key` is returned once. |
| `GET /v1/admin/api-keys` | `?user_id=...` | List API key metadata (never returns raw keys or hashes). |
| `POST /v1/admin/api-keys/{key_id}/revoke` | — | Immediately revoke a client API key. |

### Credentials (Opt-In `vault` Mode)
| Method & Path | Request Body | Description |
| --- | --- | --- |
| `POST /v1/admin/credentials` | `{"provider": str, "label": "default", "api_key": str?, "aws_region": str?, "aws_access_key_id": str?, "aws_secret_access_key": str?, "aws_session_token": str?, "use_default_aws_chain": bool}` | Store AES-256-GCM encrypted credential for any built-in or custom provider (`201`). |
| `GET /v1/admin/credentials` | — | List vault credential metadata (never returns secrets). |
| `POST /v1/admin/credentials/rotate` | `{"target_key_version": str?}` | Re-encrypt vaulted credentials under target master key version. |

### Providers & Custom OpenAI-Compatible Providers
| Method & Path | Request Body | Description |
| --- | --- | --- |
| `GET /v1/admin/providers` | — | List all registered built-in and custom providers with health/enabled metadata. |
| `POST /v1/admin/providers/{provider_id}/discover-models` | — | Run live upstream `/models` discovery on providers supporting discovery (`openai`, `anthropic`, enabled custom providers). |
| `POST /v1/admin/custom-providers` | `{"provider_id": str, "display_name": str, "base_url": str, "default_model": str, "models": list[str]?, "custom_headers": dict?, "attribution": dict?, "timeout_seconds": int (default 30), "requires_api_key": bool (default true), "allow_insecure_http": bool (default false), "allow_private_network": bool (default false), "enabled": bool (default true), "supports_streaming": bool (default true), "supports_usage_reporting": bool (default true), "supports_model_discovery": bool (default true), "supports_tools": bool (default false), "supports_structured_output": bool (default false), "max_context_tokens": int (default 128000), "max_output_tokens": int (default 4096)}` | Upsert an SSRF-validated custom provider in SQLite and register it live (`201`). |
| `GET /v1/admin/custom-providers` | — | List configured custom providers. |
| `DELETE /v1/admin/custom-providers/{provider_id}` | — | Delete custom provider from SQLite and unregister it live. |

### Pricing, Usage, Budgets & Reservations
| Method & Path | Request Body / Query Params | Description |
| --- | --- | --- |
| `POST /v1/admin/pricing` | `{"provider": str, "model_id": str, "input_price_per_million_micro_usd": int (>=0), "output_price_per_million_micro_usd": int (>=0), "source": str, "currency": "USD"}` | Register immutable pricing version (`201`). |
| `GET /v1/admin/pricing` | `?provider=...&active_only=true` | List active or historical pricing versions. |
| `GET /v1/admin/usage` | `?user_id=...&api_key_id=...&provider=...&outcome=...&limit=100` | Query auditable usage ledger. |
| `POST /v1/admin/budgets` | `{"name": str, "scope": "global"\|"user"\|"api_key", "scope_id": str?, "period": "daily"\|"monthly"\|"per_request", "limit_micro_usd": int (>=0), "currency": "USD", "reset_timezone": "UTC"}` | Create budget policy (`201`). |
| `GET /v1/admin/budgets` | `?active_only=true` | List budget policies. |
| `GET /v1/admin/budgets/{budget_id}/status` | — | Inspect current window `committed_micro_usd` and `remaining_micro_usd`. |
| `GET /v1/admin/reservations` | `?status_filter=...&api_key_id=...&limit=100` | Inspect reservations (`reserved`, `settled`, `released`, `unknown_outcome`). |

### Routing Policies, Audit Trail & Metrics
| Method & Path | Request Body / Query Params | Description |
| --- | --- | --- |
| `POST /v1/admin/routing-policies` | `{"alias": str, "targets": [{"provider": str, "model_id": str}], "max_retries_per_target": int (0..3), "allow_fallback": bool, "allow_cost_increase_on_fallback": bool (default false), "timeout_seconds": int?}` | Upsert deterministic ordered routing policy (`201`). |
| `GET /v1/admin/routing-policies` | `?active_only=true` | List routing policies. |
| `GET /v1/admin/audit-events` | `?event_type=...&request_id=...&limit=100` | Query redacted security & operational audit trail. |
| `GET /v1/admin/metrics` | — | Real-time operational metrics (JSON). |
| `GET /v1/admin/metrics/prometheus` | — | Real-time operational metrics (Prometheus text format). |
