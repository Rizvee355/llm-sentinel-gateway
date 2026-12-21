# Provider Integration Guides — LLM Sentinel Gateway

All three provider adapters implement `ProviderAdapter` (`src/sentinel/core/interfaces/providers.py`), enforce SSRF allowlists, normalize usage metadata without coercing missing values to zero, and separate pre-dispatch errors from post-dispatch ambiguous timeouts.

> **Verification Transparency:** Every adapter below is verified by automated contract tests (`tests/contract/`). **Live paid smoke tests have NOT yet been run** and remain opt-in (`SENTINEL_RUN_LIVE_TESTS=1`) so no unexpected charges are ever incurred.

---

## 1. Google Gemini (`GeminiAdapter`)

- **Official Documentation (accessed 2026-12-21):**
  - Generate Content: https://aistudio.google.com/api-reference/generate-content/generate-content
  - Streaming Generate Content: https://aistudio.google.com/api-reference/generate-content/stream-generate-content
  - API Reference: https://aistudio.google.com/api-reference
- **Allowlisted Host:** `generativelanguage.googleapis.com` (`https`, `follow_redirects=False`).
- **Authentication:** `x-goog-api-key` HTTP header (never placed in URL query strings). Configure `GEMINI_API_KEY` or mounted secret `gemini_api_key` (external mode) or store via `/v1/admin/credentials` (vault mode).
- **Default Registered Models:** `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-2.0-flash`.
- **Supported Features:** System instructions, multi-turn `user`/`assistant` messages, `max_tokens`, `temperature`, `top_p`, `stop`, SSE streaming (`?alt=sse`), and `provider_extensions.gemini` (`safetySettings`, `thinkingConfig`).
- **Unsupported Features (fail explicitly with `400 capability_unsupported`):** Tool/function calling (`tools`), `tool` role messages.
- **Usage Accounting Detail:** Extracts `usageMetadata.promptTokenCount` and sums `candidatesTokenCount + thoughtsTokenCount` into `completion_tokens` so thinking tokens are never under-counted.

### Manual Opt-In Live Smoke Test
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
- **Unsupported Features:** Tool calling (`tools`) in `v0.1.0`.

### Manual Opt-In Live Smoke Test
```bash
SENTINEL_RUN_LIVE_TESTS=1 OPENROUTER_API_KEY="<your-key>" uv run pytest -m live -k openrouter -v
```

---

## 3. AWS Bedrock (`BedrockAdapter`)

- **Official Documentation (accessed 2026-12-21):**
  - Converse API: https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html
  - ConverseStream API: https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ConverseStream.html
  - Boto3 Reference: https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/converse_stream.html
- **Authentication:** Uses the standard AWS SDK (`boto3`) default credential chain / IAM roles (`AWS_REGION`, `AWS_PROFILE`, ECS/EC2/IRSA role) by default so operators never need to paste static long-lived AWS keys. Explicit static/temporary credentials are also supported in opt-in vault mode.
- **Region & Retry Safety:** Validates region format via strict regex (`^[a-z]{2}(?:-[a-z]+)+-\d+$`) and sets botocore `retries={"max_attempts": 1}` so Sentinel's deterministic retry and budget reservation engine owns all retry decisions.
- **Default Registered Models:** `anthropic.claude-3-5-sonnet-20241022-v2:0`, `anthropic.claude-3-5-haiku-20241022-v1:0`, `amazon.nova-pro-v1:0`, `amazon.nova-lite-v1:0`.
- **Supported Features:** `Converse` and `ConverseStream`, `system` blocks, `inferenceConfig`, and `provider_extensions.bedrock` (`additionalModelRequestFields`, `guardrailConfig`).
- **Unsupported Features:** Tool calling (`tools`) in `v0.1.0`.

### Manual Opt-In Live Smoke Test
```bash
SENTINEL_RUN_LIVE_TESTS=1 SENTINEL_LIVE_BEDROCK=1 AWS_REGION=us-east-1 uv run pytest -m live -k bedrock -v
```
