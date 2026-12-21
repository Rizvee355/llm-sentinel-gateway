# Provider Integration Guides — LLM Sentinel Gateway

All six provider integrations implement `ProviderAdapter` (`src/sentinel/core/interfaces/providers.py`), enforce strict SSRF controls, normalize usage metadata without coercing missing values to zero, and separate pre-dispatch errors from post-dispatch ambiguous timeouts.

> **Verification Transparency:** Every adapter below is verified by automated contract tests (`tests/contract/`), real local TCP HTTP transport checks (`scripts/verify_e2e_terminal.py` / `tests/contract/test_custom_provider.py`), and end-to-end gateway tests. **Live paid cloud provider smoke tests have NOT yet been run** and remain opt-in (`SENTINEL_RUN_LIVE_TESTS=1`) so no unexpected charges are ever incurred.

---

## 1. Google Gemini (`GeminiAdapter`)

- **Official Documentation (accessed 2026-12-21):**
  - Generate Content: https://aistudio.google.com/api-reference/generate-content/generate-content
  - Streaming Generate Content: https://aistudio.google.com/api-reference/generate-content/stream-generate-content
- **Allowlisted Host:** `generativelanguage.googleapis.com` (`https`, `follow_redirects=False`).
- **Authentication:** `x-goog-api-key` HTTP header (never placed in URL query strings). Configure `GEMINI_API_KEY` or mounted secret `gemini_api_key` (external mode) or store via `/v1/admin/credentials` (vault mode).
- **Default Registered Models:** `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-2.0-flash`.
- **Supported Features:** System instructions, multi-turn `user`/`assistant` messages, `max_tokens`, `temperature`, `top_p`, `stop`, SSE streaming (`?alt=sse`), and `provider_extensions.gemini` (`safetySettings`, `thinkingConfig`).
- **Unsupported Features (fail explicitly with `400 capability_unsupported`):** Tool/function calling (`tools`), `tool` role messages.
- **Usage Accounting Detail:** Extracts `usageMetadata.promptTokenCount` and sums `candidatesTokenCount + thoughtsTokenCount` into `completion_tokens` so thinking tokens are never under-counted.

```bash
SENTINEL_RUN_LIVE_TESTS=1 GEMINI_API_KEY="<your-key>" uv run pytest -m live -k gemini -v
```

---

## 2. OpenRouter (`OpenRouterAdapter`)

- **Official Documentation (accessed 2026-12-21):**
  - Chat Completions: https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion
  - Streaming: https://openrouter.ai/docs/api_reference/streaming
  - Error Handling: https://openrouter.ai/docs/api_reference/errors-and-debugging
- **Allowlisted Host:** `openrouter.ai` (`https://openrouter.ai/api/v1/chat/completions`, `follow_redirects=False`).
- **Authentication:** `Authorization: Bearer <OPENROUTER_API_KEY>` plus optional `HTTP-Referer` (`SENTINEL_OPENROUTER_SITE_URL`) and `X-Title` (`SENTINEL_OPENROUTER_APP_NAME`).
- **Default Registered Models (preserving `provider/model` slugs):** `openai/gpt-4o-mini`, `anthropic/claude-3.5-sonnet`, `google/gemini-2.5-flash`, `meta-llama/llama-3.3-70b-instruct`.
- **Supported Features:** System/user/assistant messages, sampling parameters, SSE streaming (skips `: OPENROUTER PROCESSING` keep-alives, parses trailing usage chunk, detects mid-stream `{"error": ...}` frames), and `provider_extensions.openrouter` (`provider`, `transforms`, `route`).

```bash
SENTINEL_RUN_LIVE_TESTS=1 OPENROUTER_API_KEY="<your-key>" uv run pytest -m live -k openrouter -v
```

---

## 3. AWS Bedrock (`BedrockAdapter`)

- **Official Documentation (accessed 2026-12-21):**
  - Converse API: https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html
  - ConverseStream API: https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ConverseStream.html
- **Authentication:** Uses the standard AWS SDK (`boto3`) default credential chain / IAM roles (`AWS_REGION`, `AWS_PROFILE`, ECS/EC2/IRSA role) by default. Explicit static/temporary credentials are also supported in opt-in vault mode.
- **Region & Retry Safety:** Validates region format via strict regex (`^[a-z]{2}(?:-[a-z]+)+-\d+$`) and sets botocore `retries={"max_attempts": 1}` so Sentinel's deterministic retry and budget reservation engine owns all retry decisions.
- **Default Registered Models:** `anthropic.claude-3-5-sonnet-20241022-v2:0`, `anthropic.claude-3-5-haiku-20241022-v1:0`, `amazon.nova-pro-v1:0`, `amazon.nova-lite-v1:0`.

```bash
SENTINEL_RUN_LIVE_TESTS=1 SENTINEL_LIVE_BEDROCK=1 AWS_REGION=us-east-1 uv run pytest -m live -k bedrock -v
```

---

## 4. OpenAI (`OpenAIAdapter`)

- **Official Documentation (accessed 2026-12-21):**
  - Chat Completions: https://platform.openai.com/docs/api-reference/chat/create
  - Models: https://platform.openai.com/docs/api-reference/models/list
- **Allowlisted Host:** `api.openai.com` (`https://api.openai.com/v1/chat/completions` and `/v1/models`, `follow_redirects=False`).
- **Authentication:** `Authorization: Bearer <OPENAI_API_KEY>` (external env `OPENAI_API_KEY`, secret file `openai_api_key`, or vault) plus optional `OpenAI-Organization` (`SENTINEL_OPENAI_ORGANIZATION`) and `OpenAI-Project` (`SENTINEL_OPENAI_PROJECT`).
- **Default Registered Models & Capability Differentiation:**
  - Standard chat models (`gpt-4.1`, `gpt-4.1-mini`, `gpt-4.1-nano`, `gpt-4o`, `gpt-4o-mini`): support `temperature`, `top_p`, `stop`, `response_format`, `max_completion_tokens`, and SSE streaming.
  - Reasoning models (`o3-mini`, `o4-mini`): explicitly declare `supports_temperature=False`, `supports_top_p=False`, `supports_stop=False` and reject unsupported sampling parameters with `400 capability_unsupported` before upstream dispatch rather than silently dropping them.
- **Streaming & Usage Accounting:** Automatically sends `stream_options: {"include_usage": true}` on streaming requests, extracts `prompt_tokens`, `completion_tokens`, `total_tokens`, `prompt_tokens_details.cached_tokens` (`cache_read_input_tokens`), and `completion_tokens_details.reasoning_tokens` (`reasoning_tokens`). Supports live model discovery via `POST /v1/admin/providers/openai/discover-models`.

```bash
SENTINEL_RUN_LIVE_TESTS=1 OPENAI_API_KEY="<your-key>" uv run pytest -m live -k openai -v
```

---

## 5. Anthropic (`AnthropicAdapter`)

- **Official Documentation (accessed 2026-12-21):**
  - Messages API: https://docs.anthropic.com/en/api/messages
  - Streaming: https://docs.anthropic.com/en/api/messages-streaming
  - Errors: https://docs.anthropic.com/en/api/errors
- **Allowlisted Host:** `api.anthropic.com` (`https://api.anthropic.com/v1/messages` and `/v1/models`, `follow_redirects=False`).
- **Authentication & Versioning:** Sends `x-api-key: <ANTHROPIC_API_KEY>` and `anthropic-version` (`SENTINEL_ANTHROPIC_API_VERSION`, default `2023-06-01`), plus optional validated `anthropic-beta` via `provider_extensions.anthropic.beta`.
- **Deliberate Translation Layer (Not OpenAI-Interchangeable):**
  - Extracts OpenAI `system` messages into Anthropic's top-level `system` content-block array (preserving optional `cache_control` from `provider_extensions.anthropic.system_cache_control`).
  - Validates that the first non-system message has role `user` and rejects `tool` role messages explicitly.
  - Explicitly rejects OpenAI `response_format` (`400 capability_unsupported`) and simultaneous `temperature` + `top_p` (`400 invalid_request`) before dispatch instead of silently discarding parameters.
- **Usage & Cache Accounting:** Merges `message_start` (`input_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`) and `message_delta` (`output_tokens`) on SSE streams, summing `input_tokens + cache_creation_input_tokens + cache_read_input_tokens` conservatively into `prompt_tokens` while preserving individual cache token fields.
- **Error Classification:** Classifies HTTP `529` (`overloaded_error`) and `429` (`rate_limit_error`) as retryable/fallback-eligible transient failures; `401`/`403` never trigger fallback.

```bash
SENTINEL_RUN_LIVE_TESTS=1 ANTHROPIC_API_KEY="<your-key>" uv run pytest -m live -k anthropic -v
```

---

## 6. Custom OpenAI-Compatible Providers (`CustomOpenAICompatibleAdapter`)

Administrators can dynamically register any OpenAI-compatible inference server (local Ollama, vLLM, LiteLLM, or a remote self-hosted endpoint) via `POST /v1/admin/custom-providers`. Configurations persist in SQLite (`custom_providers` table) and reload automatically on gateway restart.

### Security Model (Safe-by-Default)
- **Remote endpoints require `https://` by default.**
- **Local HTTP (`http://`) is denied by default** and requires all three explicit opt-ins:
  1. Server env: `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true`
  2. Server env host allowlist: `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS='["localhost","127.0.0.1"]'`
  3. Provider config: `"allow_insecure_http": true` and `"allow_private_network": true`
- **Private/loopback networks are denied by default** unless explicitly allowlisted via `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS` or `SENTINEL_TRUSTED_PRIVATE_PROVIDER_CIDRS`.
- **Cloud metadata & link-local addresses (`169.254.0.0/16`, `fe80::/10`, `0.0.0.0/8`) are unconditionally blocked.**
- **DNS-rebinding mitigation:** Every dispatch resolves DNS, validates all returned IPs, pins the outbound request to the validated IP literal, sends the original `Host` header, and sets TLS `sni_hostname` for HTTPS.
- **Redirects are blocked** (`follow_redirects=False`), custom headers reject CRLF and forbidden override headers (`Host`, `Authorization`, `Cookie`, `X-Forwarded-*`), and **API keys are never stored in `custom_providers`** (supply via `SENTINEL_CUSTOM_PROVIDER_<ID>_API_KEY`, secret file `<id>_api_key`, or the AES-256-GCM vault).

### Example 1: Local Ollama (No API Key Required)
```bash
# In .env:
# SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true
# SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS=["localhost","127.0.0.1"]

curl -X POST http://127.0.0.1:8000/v1/admin/custom-providers \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider_id": "local-ollama",
    "display_name": "Local Ollama",
    "base_url": "http://localhost:11434/v1",
    "default_model": "qwen3:8b",
    "models": ["qwen3:8b"],
    "requires_api_key": false,
    "allow_insecure_http": true,
    "allow_private_network": true,
    "supports_streaming": true,
    "supports_usage_reporting": true,
    "supports_model_discovery": true
  }'
```

### Example 2: Authenticated Remote Inference Gateway (HTTPS)
```bash
# Supply key via env: SENTINEL_CUSTOM_PROVIDER_MY_CUSTOM_INFERENCE_API_KEY=...
# (or store in vault via POST /v1/admin/credentials with {"provider": "my-custom-inference", "api_key": "..."})

curl -X POST http://127.0.0.1:8000/v1/admin/custom-providers \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider_id": "my-custom-inference",
    "display_name": "My Custom Inference",
    "base_url": "https://inference.example.com/v1",
    "default_model": "custom-model",
    "requires_api_key": true,
    "supports_streaming": true,
    "supports_structured_output": false
  }'
```

> **Compatibility Honesty:** OpenAI-compatible servers differ in SSE usage reporting, structured output (`response_format`), and model discovery. Unsupported capabilities explicitly return `400 capability_unsupported` before dispatch; omitted usage metadata is never coerced to `$0` and conservatively retains the budget reservation as `unknown_outcome`.
