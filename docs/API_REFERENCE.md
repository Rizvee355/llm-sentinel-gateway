# API Reference — LLM Sentinel Gateway

All responses include `X-Request-ID`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`.

## Authentication Model

- **Public Inference Endpoints (`/v1/chat/completions`, `/v1/models`):** Require `Authorization: Bearer sgw_<key>` with appropriate scope (`inference:chat`, `models:read`).
- **Administrative Endpoints (`/v1/admin/*`):** Require `X-Admin-Key: <SENTINEL_ADMIN_API_KEY>`. Client API keys are strictly rejected.
- **Operational Probes (`/health`, `/ready`):** Unauthenticated, minimal safe responses without secrets or DSNs.

---

## Standard Error Envelope

Every error returns JSON with redacted messages and no stack traces:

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

| HTTP Status | Category / Meaning |
| --- | --- |
| `400` | Validation error, invalid model ID, or `capability_unsupported` (e.g., `response_format` on Anthropic or custom `temperature` on OpenAI `o3-mini`) |
| `401` | Missing, invalid, revoked, or expired key |
| `402` | `budget_exceeded` — denied before provider dispatch (never triggers fallback) |
| `403` | Insufficient scope, `model_not_allowed`, or SSRF/policy denial |
| `404` | Unknown model, provider, alias, user, key, or budget |
| `413` | Request body exceeds `SENTINEL_MAX_REQUEST_BODY_BYTES` |
| `422` | `pricing_unavailable` — no active versioned pricing configured for model |
| `429` | Per-key RPM or concurrency limit exceeded (`Retry-After` header included) or upstream rate limit |
| `502` | Provider authentication or upstream bad gateway |
| `503` | `budget_unverifiable` / database locked or unavailable (fail closed) or upstream unavailable (`529` overloaded) |
| `504` | Pre-dispatch or post-dispatch provider timeout |

---

## Operational Endpoints

- `GET /health` → `200 {"status": "ok", "version": "0.1.0"}`
- `GET /ready` → `200 {"status": "ready", "version": "0.1.0", "checks": {"database": "ok"}}` (or `503` if database check fails)

---

## Public OpenAI-Compatible Inference Endpoints

### `GET /v1/models`
Scope: `models:read`. Returns active provider models (with `sentinel_capabilities` metadata) and routing aliases permitted for the authenticated API key.

### `POST /v1/chat/completions`
Scope: `inference:chat`.

Request body:
```json
{
  "model": "openai:gpt-4.1-mini",
  "messages": [
    {"role": "system", "content": "Be concise."},
    {"role": "user", "content": "Explain atomic reservations in one sentence."}
  ],
  "max_tokens": 128,
  "temperature": 0.2,
  "stream": false,
  "response_format": null,
  "provider_extensions": {}
}
```

Supported `model` forms:
- Provider-qualified: `"openai:gpt-4.1-mini"`, `"anthropic:claude-sonnet-4-20250514"`, `"local-ollama:qwen3:8b"`, `"bedrock:amazon.nova-lite-v1:0"`
- Bare registered model ID: `"gemini-2.5-flash"`, `"qwen3:8b"`
- Routing policy alias: `"resilient-chat"`

Response headers include `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`, `X-Concurrency-Limit`, `X-Concurrency-Active`, `X-Sentinel-Provider`, `X-Sentinel-Model`, and `X-Sentinel-Reservation-ID`.

When `"stream": true`, the endpoint returns `text/event-stream` with OpenAI-compatible `data: {...}\n\n` chunks ending with `data: [DONE]\n\n`.

---

## Administrative Endpoints (`X-Admin-Key`)

| Method & Path | Description |
| --- | --- |
| `POST /v1/admin/users` | Create a gateway user |
| `GET /v1/admin/users` | List gateway users |
| `POST /v1/admin/api-keys` | Issue a scoped client API key (raw secret returned once) |
| `GET /v1/admin/api-keys` | List API key metadata (never returns raw keys or hashes) |
| `POST /v1/admin/api-keys/{key_id}/revoke` | Immediately revoke a client API key |
| `POST /v1/admin/credentials` | Store encrypted provider credential for any built-in or custom provider (opt-in `vault` mode only) |
| `GET /v1/admin/credentials` | List vault credential metadata (never returns secrets) |
| `POST /v1/admin/credentials/rotate` | Re-encrypt vaulted credentials under target master key version |
| `POST /v1/admin/custom-providers` | Register or update an SSRF-validated custom OpenAI-compatible provider (persisted in SQLite) |
| `GET /v1/admin/custom-providers` | List configured custom OpenAI-compatible providers |
| `DELETE /v1/admin/custom-providers/{provider_id}` | Remove a custom provider from SQLite and unregister it live |
| `POST /v1/admin/providers/{provider_id}/discover-models` | Query upstream `/models` on providers supporting live model discovery (`openai`, `anthropic`, enabled custom providers) |
| `GET /v1/admin/providers` | List all registered built-in and custom provider adapters and health status |
| `POST /v1/admin/pricing` | Register a new immutable pricing version (`micro-USD` per 1M tokens) |
| `GET /v1/admin/pricing` | List active or historical pricing versions |
| `GET /v1/admin/usage` | Read-only usage ledger filtered by `user_id`, `api_key_id`, `provider`, `outcome` |
| `POST /v1/admin/budgets` | Create a budget (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`) |
| `GET /v1/admin/budgets` | List budget policies |
| `GET /v1/admin/budgets/{budget_id}/status` | Inspect current window committed & remaining `micro-USD` |
| `GET /v1/admin/reservations` | Inspect budget reservations (`reserved`, `settled`, `released`, `unknown_outcome`) |
| `POST /v1/admin/routing-policies` | Upsert deterministic routing alias, ordered targets, retries, and fallback rules |
| `GET /v1/admin/routing-policies` | List routing policies |
| `GET /v1/admin/audit-events` | Query redacted security & operational audit trail |
| `GET /v1/admin/metrics` | Real-time operational counters/gauges (JSON) |
| `GET /v1/admin/metrics/prometheus` | Real-time operational metrics in Prometheus exposition format |
