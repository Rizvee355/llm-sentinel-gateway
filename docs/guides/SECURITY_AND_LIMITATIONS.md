# Security Posture & Explicit Limitations — LLM Sentinel Gateway

This guide summarizes the verified security controls and non-negotiable architectural limitations every developer should understand before integrating or deploying LLM Sentinel Gateway.

For full threat analysis and operational checklists, see [THREAT_MODEL.md](../../THREAT_MODEL.md), [SECURITY.md](../../SECURITY.md), [Budget Accounting](../BUDGET_ACCOUNTING.md), and [Credential Vault Guide](../security/CREDENTIAL_VAULT_GUIDE.md).

---

## 1. Explicit Limitations & Honest Boundaries

### Deterministic Provider-Level Fallback Only (No Automatic Model Substitution)
- Routing and fallback follow explicit administrator-defined ordered targets (`POST /v1/admin/routing-policies`).
- Sentinel **never** autonomously chooses models, uses AI/heuristics to swap models, or silently falls back to an unconfigured model.
- Fallback occurs **only** on classified transient failures (`429`, `503`, `529`, pre-dispatch `ConnectTimeout`) when `allow_fallback=true` and within the request deadline.
- Fallback is **strictly forbidden** on budget denial (`402`), authentication errors (`401`/`403`), validation errors, capability errors (`400`), policy denials (`403`), post-dispatch read timeouts (`504`), or when a fallback target costs more than the primary target (unless `allow_cost_increase_on_fallback=true` is explicitly set).

### Gateway-Side Budget Admission Controls ≠ Hard Upstream Billing Caps
- Sentinel prevents admitting requests whose conservative pre-dispatch estimate exceeds configured `global`, `user`, `api_key`, or `per_request` budgets (serialized atomically in SQLite `BEGIN IMMEDIATE` transactions using integer `micro-USD`).
- However, **gateway budgets cannot guarantee an absolute upstream provider billing cap**:
  - Pre-dispatch input token counts are heuristic estimates, not exact provider tokenizer counts.
  - Operator-registered `pricing_versions` can lag behind provider price changes or specialized cached-token billing tiers.
  - Post-dispatch timeouts, mid-stream disconnects, or missing provider usage metadata leave actual provider spend ambiguous (Sentinel conservatively retains the reservation as `unknown_outcome`, never coercing missing usage to `$0`).
- Operators should still configure spending limits/alerts directly in each upstream provider's billing console.

### Single-Instance SQLite Deployment Only
- Persistence uses SQLite (`WAL`, `busy_timeout`, `foreign_keys=ON`, `BEGIN IMMEDIATE`), and per-key RPM/concurrency rate limits live in process memory (no Redis).
- Only **single-instance, single-worker (`--workers 1`)** deployment is supported. Horizontal multi-instance scaling and shared SQLite files across multiple processes are unsupported.

### Tool / Function Calling, `/v1/messages`, & Multimodal Boundaries
- **Tool / function calling (`v0.2.0`):** `tools`, `tool_choice`, `tool_calls`/`tool_use`, and `tool_result` (sync and SSE streaming) are supported on `openai` (non-reasoning chat models: `gpt-4.1`, `gpt-4.1-mini`, `gpt-4o`, `gpt-4o-mini`), `anthropic` (`claude-sonnet-4-20250514`, `claude-3-7-sonnet-20250219`, `claude-3-5-haiku-20241022`), `openrouter`, and `custom` providers when explicitly configured with `supports_tools=true`. `gemini`, `bedrock`, OpenAI reasoning models (`o3-mini`, `o4-mini`), and default custom providers explicitly reject `tools` with `400 capability_unsupported`.
- **No multimodal media blocks:** Text-only content block arrays (`[{"type": "text", "text": "..."}]`) are accepted and normalized, while non-text media blocks (`image_url`, `image`, `input_audio`, `document`) are explicitly rejected (`400 multimodal_unsupported`) because conservative pre-dispatch `micro-USD` reservations require modality-specific tokenizers/pricing tables.
- **Endpoint surface:** Public inference endpoints are `POST /v1/chat/completions`, `POST /v1/messages` (Anthropic Messages compatible ingress supporting `x-api-key` or `Authorization: Bearer`), and `GET /v1/models`. OpenAI `/v1/responses`, Anthropic `/v1/messages/count_tokens`, embeddings, images, audio, and batch endpoints are not implemented. Live third-party CLI tools such as Claude Code have not been end-to-end certified against beta-specific features.

### Provider-Specific Parameter & Compatibility Limitations
- **OpenAI reasoning models (`o3-mini`, `o4-mini`):** Reject `temperature`, `top_p`, and `stop` (`400 capability_unsupported`).
- **Anthropic:** Rejects `response_format` (`400`), rejects simultaneous `temperature` + `top_p` (`400`), and requires the first non-system message to have role `user`.
- **Custom OpenAI-compatible endpoints:** Third-party servers (Ollama, vLLM, LiteLLM, etc.) differ in SSE usage chunk support, structured output support, and error formats. Do not assume identical behavior across custom endpoints.

### Verification & Security Certification Honesty
- **No formal security certification or penetration test:** Automated adversarial security tests (`tests/security/`) and `pip-audit` (`0` known vulnerabilities) reduce defect risk, but this project has **not** undergone an independent third-party penetration test or formal certification.
- **No paid live provider spend run in CI:** All automated and terminal verification runs use controlled test doubles and real local mock HTTP servers ([Verification Matrix](../VERIFICATION_MATRIX.md)). Always run opt-in live smoke tests (`SENTINEL_RUN_LIVE_TESTS=1`) against your own provider account before trusting live cloud traffic.

---

## 2. Core Security Controls Verified in Code

- **Key Isolation & Hashing:** Client keys (`sgw_...`) use 256-bit CSPRNG entropy and one-way keyed HMAC-SHA256 hashing (`SENTINEL_API_KEY_PEPPER`). Admin routes (`/v1/admin/*`) strictly require `X-Admin-Key`.
- **Credential Protection:** Default external resolution (mounted secrets / `os.environ` / AWS IAM chain); opt-in AES-256-GCM vault with external master keys, AAD row binding, and rotation. `custom_providers` never stores plaintext API keys.
- **SSRF & DNS-Rebinding Protection:** Hardcoded HTTPS allowlists for all five built-in providers; DNS validation + IP-pinned outbound URLs + TLS `sni_hostname` + redirect blocking (`follow_redirects=False`) + triple-gated local HTTP opt-in + unconditional cloud metadata (`169.254.0.0/16`, `fe80::/10`) blocking for custom providers.
- **Redaction by Default:** `structlog` JSON redaction and OTEL `safe_span` scrub credentials (`AIza`, `sk-or-`, `sk-proj-`, `sk-ant-`, `AKIA/ASIA`, `sgw_`, `Bearer`) and prompt content (`SENTINEL_LOG_PROMPT_CONTENT=false`).
- **Deployment Boundary:** Bind to `127.0.0.1` by default; place behind a TLS-terminating reverse proxy and restrict `/v1/admin/*` network access before exposing beyond localhost.
