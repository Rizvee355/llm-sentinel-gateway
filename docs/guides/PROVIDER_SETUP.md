# Provider Setup Guide — LLM Sentinel Gateway

LLM Sentinel Gateway supports **six provider categories** behind a single OpenAI-compatible inference surface (`POST /v1/chat/completions` and `GET /v1/models`). All providers pass through the same authentication, rate-limiting, versioned pricing, atomic budget reservation, observability, and audit pipeline.

---

## Credential Resolution Overview

Before configuring any provider, understand how credentials are resolved ([`ExternalCredentialResolver`](../../src/sentinel/modules/credentials/external.py) vs [`VaultCredentialResolver`](../../src/sentinel/modules/credentials/vault.py)):

1. **External Mode (`SENTINEL_CREDENTIAL_MODE=external`, default):**
   - Checks mounted secret file `<SENTINEL_EXTERNAL_SECRETS_DIR>/<secret_filename>` first (when `SENTINEL_EXTERNAL_SECRETS_DIR` is set).
   - Otherwise reads the provider's environment variable from the **process environment** (`os.environ`).
   - For **AWS Bedrock**, uses the standard `boto3` AWS IAM / default credential chain.
   - *Local `uv` note:* Export provider keys in your shell before running `uv run sentinel-gateway`; `.env` alone only populates `SENTINEL_*` Pydantic Settings fields unless launched via Docker Compose (`env_file: .env`).
2. **Encrypted Vault Mode (`SENTINEL_CREDENTIAL_MODE=vault`, opt-in):**
   - Stores AES-256-GCM encrypted credentials in SQLite (`provider_credentials`) using external master keys (`SENTINEL_VAULT_MASTER_KEYS_JSON`).
   - Store any built-in or custom provider key via `POST /v1/admin/credentials`. See [Credential Vault Guide](../security/CREDENTIAL_VAULT_GUIDE.md).

## Model Identifier Format

Requests to `POST /v1/chat/completions` accept three `model` formats:
1. **Provider-qualified (recommended — unambiguous):** `"<provider_id>:<model_id>"`, e.g., `"openai:gpt-4.1-mini"`, `"anthropic:claude-sonnet-4-20250514"`, `"bedrock:amazon.nova-lite-v1:0"`, `"local-ollama:qwen3:8b"`, `"xkiro:qwen/qwen3.8-max:free"`.
2. **Bare registered model ID:** `"gemini-2.5-flash"`, `"openai/gpt-4o-mini"`, `"qwen3:8b"` (colon-safe resolution checks if the prefix before the first `:` matches a registered provider key before splitting).
3. **Routing policy alias:** `"smart-chat"` (configured via `POST /v1/admin/routing-policies`).

> **Pricing Requirement:** Regardless of provider, every `provider` + `model_id` must have an active pricing version registered via `POST /v1/admin/pricing` (use `0` micro-USD for local or free-tier models). Unknown pricing intentionally fails closed with `422 pricing_unavailable`.

---

## 1. Google Gemini (`gemini`)

- **Upstream Endpoint:** `https://generativelanguage.googleapis.com/v1beta` (pinned HTTPS allowlist, `follow_redirects=False`).
- **Authentication:** `x-goog-api-key` HTTP header (never in URL query parameters).
  - External env var: `GEMINI_API_KEY`
  - Secret file: `<SENTINEL_EXTERNAL_SECRETS_DIR>/gemini_api_key`
  - Vault provider key: `"gemini"`
- **Registered Default Models:**
  - `gemini-2.5-flash` (max context: `1,048,576`, max output: `65,536`)
  - `gemini-2.5-pro` (max context: `1,048,576`, max output: `65,536`)
  - `gemini-2.0-flash` (max context: `1,048,576`, max output: `8,192`)
- **Model Identifier Example:** `"gemini:gemini-2.5-flash"` or `"gemini-2.5-flash"`.
- **Streaming & Usage:** SSE streaming (`?alt=sse`) supported. Usage extracts `promptTokenCount` and sums `candidatesTokenCount + thoughtsTokenCount` into `completion_tokens` so thinking tokens are never under-counted.
- **Provider Extensions (`provider_extensions.gemini`):** `safetySettings`, `thinkingConfig`.
- **Limitations:**
  - `tools` / function calling, `tool` role messages, `response_format`, and live model discovery are unsupported (`400 capability_unsupported`).
  - String-only message content (no multimodal content arrays).

---

## 2. OpenRouter (`openrouter`)

- **Upstream Endpoint:** `https://openrouter.ai/api/v1/chat/completions` (pinned HTTPS allowlist, `follow_redirects=False`).
- **Authentication:** `Authorization: Bearer` + optional attribution headers `HTTP-Referer` (`SENTINEL_OPENROUTER_SITE_URL`) and `X-Title` (`SENTINEL_OPENROUTER_APP_NAME`).
  - External env var: `OPENROUTER_API_KEY`
  - Secret file: `<SENTINEL_EXTERNAL_SECRETS_DIR>/openrouter_api_key`
  - Vault provider key: `"openrouter"`
- **Registered Default Models (preserving `vendor/model` slugs):**
  - `openai/gpt-4o-mini`
  - `anthropic/claude-3.5-sonnet`
  - `google/gemini-2.5-flash`
  - `meta-llama/llama-3.3-70b-instruct`
- **Model Identifier Example:** `"openrouter:openai/gpt-4o-mini"` or `"openai/gpt-4o-mini"`.
- **Streaming & Usage:** SSE streaming supported; skips `: OPENROUTER PROCESSING` keep-alive comments, extracts trailing usage chunk, and detects mid-stream `{"error": ...}` payloads.
- **Provider Extensions (`provider_extensions.openrouter`):** `provider`, `transforms`, `route`.
- **Limitations:**
  - `tools` / function calling, `response_format`, and live model discovery are unsupported (`400 capability_unsupported`).

---

## 3. AWS Bedrock (`bedrock`)

- **Upstream API:** Official AWS Bedrock Runtime `Converse` and `ConverseStream` via `boto3` (`retries={"max_attempts": 1}` so Sentinel owns retry and budget admission decisions).
- **Authentication & Configuration:**
  - Default external mode uses the standard AWS SDK credential chain (IAM role, EC2/ECS/IRSA metadata, `AWS_PROFILE`, or `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`).
  - Region: `AWS_REGION` or `SENTINEL_BEDROCK_REGION` (default `us-east-1`; validated against strict AWS region regex). Optional `AWS_PROFILE` or `SENTINEL_BEDROCK_PROFILE`.
  - Vault mode supports explicit `aws_access_key_id` / `aws_secret_access_key` / `aws_session_token` or `use_default_aws_chain: true`.
- **Registered Default Models:**
  - `anthropic.claude-3-5-sonnet-20241022-v2:0`
  - `anthropic.claude-3-5-haiku-20241022-v1:0`
  - `amazon.nova-pro-v1:0`
  - `amazon.nova-lite-v1:0`
- **Model Identifier Example:** `"bedrock:amazon.nova-lite-v1:0"` or `"amazon.nova-lite-v1:0"`.
- **Streaming & Usage:** `ConverseStream` supported; extracts `inputTokens`, `outputTokens`, `totalTokens` from `metadata.usage`.
- **Provider Extensions (`provider_extensions.bedrock`):** `additionalModelRequestFields`, `guardrailConfig`.
- **Limitations:**
  - `tools`, `response_format`, and live model discovery are unsupported (`400 capability_unsupported`).
  - Target model access must be enabled in your AWS account and selected region.

---

## 4. Native OpenAI (`openai`)

- **Upstream Endpoints:** `https://api.openai.com/v1/chat/completions` and `https://api.openai.com/v1/models` (pinned HTTPS allowlist, `follow_redirects=False`).
- **Authentication & Configuration:**
  - External env var: `OPENAI_API_KEY`
  - Secret file: `<SENTINEL_EXTERNAL_SECRETS_DIR>/openai_api_key`
  - Vault provider key: `"openai"`
  - Optional scoping headers: `SENTINEL_OPENAI_ORGANIZATION` (`OpenAI-Organization`), `SENTINEL_OPENAI_PROJECT` (`OpenAI-Project`).
- **Registered Default Models & Capability Matrix:**
  - Standard chat models (`gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `gpt-4o-mini`): support `stream`, `temperature`, `top_p`, `stop`, `response_format`, `max_completion_tokens`, and live model discovery.
  - Reasoning models (`o4-mini`, `o3-mini`): support `stream`, `response_format`, `max_completion_tokens`, and model discovery; **reject** `temperature`, `top_p`, `stop`, and `tools` with `400 capability_unsupported` before dispatch.
- **Model Identifier Example:** `"openai:gpt-4.1-mini"`, `"openai:o4-mini"`.
- **Streaming & Usage:** Automatically includes `stream_options: {"include_usage": true}` on streaming requests. Normalizes `prompt_tokens`, `completion_tokens`, `total_tokens`, `cache_read_input_tokens` (from `prompt_tokens_details.cached_tokens`), and `reasoning_tokens` (from `completion_tokens_details.reasoning_tokens`).
- **Model Discovery:** `POST /v1/admin/providers/openai/discover-models`.
- **Limitations:**
  - Although `gpt-4.1` / `gpt-4o` adapters accept the `tools` request field, Sentinel's normalized response envelope only returns text `choices[0].message.content` and does **not** return structured `tool_calls` arrays. Do not rely on tool/function calling workflows through the gateway.
  - String-only message `content` (no multimodal arrays).

---

## 5. Native Anthropic (`anthropic`)

- **Upstream Endpoints:** `https://api.anthropic.com/v1/messages` and `https://api.anthropic.com/v1/models` (pinned HTTPS allowlist, `follow_redirects=False`).
- **Authentication & Configuration:**
  - Sends `x-api-key` and `anthropic-version` (`SENTINEL_ANTHROPIC_API_VERSION`, default `2023-06-01`).
  - External env var: `ANTHROPIC_API_KEY`
  - Secret file: `<SENTINEL_EXTERNAL_SECRETS_DIR>/anthropic_api_key`
  - Vault provider key: `"anthropic"`
- **Registered Default Models:**
  - `claude-sonnet-4-20250514` (max context: `200,000`, max output: `64,000`)
  - `claude-3-7-sonnet-20250219` (max context: `200,000`, max output: `64,000`)
  - `claude-3-5-haiku-20241022` (max context: `200,000`, max output: `8,192`)
- **Model Identifier Example:** `"anthropic:claude-sonnet-4-20250514"`.
- **Deliberate Translation Layer:** Clients call Sentinel's OpenAI-compatible `POST /v1/chat/completions`; Sentinel translates internally to Anthropic's Messages API:
  - Extracts OpenAI `system` messages into top-level `system` content blocks (supporting optional `provider_extensions.anthropic.system_cache_control` and `provider_extensions.anthropic.beta`).
  - Requires the first non-system message to have role `user`.
  - Explicitly rejects `response_format` (`400 capability_unsupported`), `tools` (`400 capability_unsupported`), `tool` role messages (`400`), and simultaneous `temperature` + `top_p` (`400 invalid_request`).
- **Streaming & Usage:** Parses Anthropic's typed SSE events (`message_start`, `content_block_delta`, `message_delta`, `message_stop`, `error`, `ping`). Merges input + cache tokens from `message_start` and output tokens from `message_delta`, conservatively folding `cache_creation_input_tokens` + `cache_read_input_tokens` into `prompt_tokens` while exposing individual cache fields in `usage`. Classifies HTTP `529` (`overloaded_error`) as retryable/fallback-eligible.
- **Model Discovery:** `POST /v1/admin/providers/anthropic/discover-models`.
- **Limitations:**
  - Sentinel does **not** expose a native `/v1/messages` ingress route—applications must call `/v1/chat/completions` (see [Integration Guide](INTEGRATION_GUIDE.md)).

---

## 6. Custom OpenAI-Compatible Providers (`<provider_id>`)

Administrators can dynamically register any OpenAI-compatible server (local Ollama, vLLM, self-hosted inference gateways, or third-party OpenAI-compatible APIs) via `POST /v1/admin/custom-providers`. Records persist in SQLite (`custom_providers`) and reload automatically on restart.

- **Provider ID Format:** Lowercase slug `^[a-z0-9][a-z0-9_-]{1,47}$` (cannot collide with built-in IDs `gemini`, `openrouter`, `bedrock`, `openai`, `anthropic`).
- **Credential Setup (never stored plaintext in `custom_providers`):**
  - If `requires_api_key: false`: no credential needed (e.g., local Ollama).
  - If `requires_api_key: true`:
    - External env var: `SENTINEL_CUSTOM_PROVIDER_<UPPER_SNAKE_ID>_API_KEY` (e.g., `provider_id="my-inference"` → `SENTINEL_CUSTOM_PROVIDER_MY_INFERENCE_API_KEY`).
    - Secret file: `<SENTINEL_EXTERNAL_SECRETS_DIR>/<lower_snake_id>_api_key`.
    - Vault mode: `POST /v1/admin/credentials` with `{"provider": "<provider_id>", "api_key": "..."}`.
- **Security Controls (`ssrf.py`):**
  - Remote endpoints **require `https://`** by default.
  - Local `http://` requires **all three** explicit opt-ins: `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true`, host in `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS`, and `allow_insecure_http: true` + `allow_private_network: true` on the provider.
  - Private/loopback IPs are denied unless allowlisted via `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS` or `SENTINEL_TRUSTED_PRIVATE_PROVIDER_CIDRS`.
  - Cloud metadata/link-local ranges (`169.254.0.0/16`, `fe80::/10`, `0.0.0.0/8`) are unconditionally blocked.
  - DNS resolution is validated and IP-pinned on every dispatch (`Host` + TLS `sni_hostname`), redirects are blocked (`follow_redirects=False`), and `custom_headers` reject CRLF and forbidden override headers (`Host`, `Authorization`, `Cookie`, `X-Forwarded-*`).

### Verified Example A — Local Ollama (No API Key)

Set in `.env` (or shell):
```bash
SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true
SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS='["localhost","127.0.0.1"]'
```

Register provider & `$0` pricing:
```bash
curl -fsS -X POST http://127.0.0.1:8000/v1/admin/custom-providers \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider_id": "local-ollama",
    "display_name": "Local Ollama",
    "base_url": "http://127.0.0.1:11434/v1",
    "default_model": "qwen3:8b",
    "models": ["qwen3:8b"],
    "requires_api_key": false,
    "allow_insecure_http": true,
    "allow_private_network": true,
    "timeout_seconds": 60,
    "supports_streaming": true,
    "supports_usage_reporting": true,
    "supports_model_discovery": true
  }'

curl -fsS -X POST http://127.0.0.1:8000/v1/admin/pricing \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "local-ollama",
    "model_id": "qwen3:8b",
    "input_price_per_million_micro_usd": 0,
    "output_price_per_million_micro_usd": 0,
    "source": "local-self-hosted"
  }'
```

Invoke with `"model": "local-ollama:qwen3:8b"` (or bare `"qwen3:8b"`).

### Verified Example B — Authenticated Remote HTTPS Provider

Export key before starting the gateway:
```bash
export SENTINEL_CUSTOM_PROVIDER_MY_INFERENCE_API_KEY="your-provider-key"
```

Register provider:
```bash
curl -fsS -X POST http://127.0.0.1:8000/v1/admin/custom-providers \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider_id": "my-inference",
    "display_name": "My Remote Inference",
    "base_url": "https://inference.example.com/v1",
    "default_model": "custom-model",
    "models": ["custom-model"],
    "requires_api_key": true,
    "timeout_seconds": 30,
    "supports_streaming": true,
    "supports_structured_output": false
  }'
```

- **Custom Provider Limitations:** Third-party OpenAI-compatible servers vary significantly in SSE usage chunks, `response_format`, and error envelopes. Configure capability flags accurately; omitted upstream usage is never coerced to `$0` and conservatively holds the budget reservation as `unknown_outcome`.

---

## Opt-In Manual Live Smoke Tests

All automated tests use deterministic test doubles or local mock HTTP servers. Live provider smoke tests are disabled by default and require explicit opt-in:

```bash
SENTINEL_RUN_LIVE_TESTS=1 GEMINI_API_KEY="..." uv run pytest -m live -k gemini -v
SENTINEL_RUN_LIVE_TESTS=1 OPENROUTER_API_KEY="..." uv run pytest -m live -k openrouter -v
SENTINEL_RUN_LIVE_TESTS=1 SENTINEL_LIVE_BEDROCK=1 AWS_REGION=us-east-1 uv run pytest -m live -k bedrock -v
SENTINEL_RUN_LIVE_TESTS=1 OPENAI_API_KEY="..." uv run pytest -m live -k openai -v
SENTINEL_RUN_LIVE_TESTS=1 ANTHROPIC_API_KEY="..." uv run pytest -m live -k anthropic -v
```
