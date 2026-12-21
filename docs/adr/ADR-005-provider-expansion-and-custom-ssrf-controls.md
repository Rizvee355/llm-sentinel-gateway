# ADR-005: Provider Expansion (OpenAI, Anthropic, Custom OpenAI-Compatible) and Custom Endpoint SSRF Controls

- **Status:** Accepted
- **Date:** 2026-12-21
- **Deciders:** LLM Sentinel Gateway Architecture

## Context

`v0.1.0` shipped with three built-in provider adapters (`gemini`, `openrouter`, `bedrock`) backed by a `ProviderId` enum and hardcoded per-provider HTTPS host allowlists (`ADR-004`). To make the gateway broadly useful across real developer workflows while preserving the frozen modular monolith and SQLite-first architecture, we need:

1. Native **OpenAI** Chat Completions API support (`openai`) with reasoning-model parameter awareness and streaming usage capture.
2. Native **Anthropic** Messages API support (`anthropic`) with an explicit translation layer (top-level `system`, content blocks, cache token metadata, native SSE events, HTTP `529` overloaded classification).
3. Configurable **Custom OpenAI-Compatible** providers (e.g., local Ollama/vLLM or self-hosted remote inference gateways) without hardcoding specific local runtimes or weakening SSRF protections.

Additionally, live-process 16-way concurrent HTTP testing revealed SQLite header and lock-upgrade contention under `NullPool` + deferred `BEGIN` write paths.

## Decisions

### 1. Dynamic `str`-Keyed Provider Registry with Validated Identifiers
- Keep `ProviderId` enum for the five built-in providers (`gemini`, `openrouter`, `bedrock`, `openai`, `anthropic`) while widening internal registry, credential, routing, pricing, and usage provider keys to validated lowercase slugs (`^[a-z0-9][a-z0-9_-]{1,47}$`) via `validate_provider_key()`.
- Persist custom provider configurations in SQLite (`custom_providers`, Alembic migration `0006_custom_providers`) and reload enabled custom providers automatically during FastAPI lifespan startup.
- Handle colon-containing model identifiers (such as Ollama `qwen3:8b` and Bedrock `amazon.nova-lite-v1:0`) deterministically in `ProviderRegistry.find_provider_for_model()` by checking whether the prefix before the first `:` matches a registered provider key before splitting.

### 2. Deliberate Per-Provider Translation & Capability Enforcement
- **OpenAI (`OpenAIAdapter`):** Targets `https://api.openai.com/v1` (pinned allowlist), sends `Authorization: Bearer` plus optional `OpenAI-Organization` / `OpenAI-Project`, uses `max_completion_tokens`, sends `stream_options: {"include_usage": true}` for SSE streams, normalizes `cached_tokens` / `reasoning_tokens`, supports `/v1/models` discovery, and enforces reasoning-model capability guards (`o3-mini`, `o4-mini` reject custom `temperature`, `top_p`, `stop`).
- **Anthropic (`AnthropicAdapter`):** Targets `https://api.anthropic.com/v1` (pinned allowlist), sends `x-api-key` + `anthropic-version` (`2023-06-01`), extracts system prompts into top-level `system` blocks, requires the first non-system message to be `user`, rejects unsupported OpenAI semantics (`response_format`, simultaneous `temperature` + `top_p`) explicitly before dispatch, merges `message_start` and `message_delta` SSE usage (including `cache_creation_input_tokens` and `cache_read_input_tokens` conservatively into prompt tokens), and classifies HTTP `529` overloaded as retryable transient failure.
- **Custom OpenAI-Compatible (`CustomOpenAICompatibleAdapter`):** Reads per-provider capability flags (`supports_streaming`, `supports_usage_reporting`, `supports_model_discovery`, `supports_tools`, `supports_structured_output`) from SQLite; unsupported features fail cleanly before upstream dispatch (`400 capability_unsupported`). Missing upstream usage is never coerced to zero and triggers conservative reservation holds.

### 3. Defense-in-Depth SSRF & DNS-Rebinding Controls for Custom Providers (`ssrf.py`)
Custom endpoints are admin-configured only (never accepted from client inference request bodies) and enforced on both registration and every dispatch:
- **HTTPS by default** for all remote providers.
- **Triple-gated local HTTP opt-in:** plain `http://` requires (a) server env `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true`, (b) hostname present in `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS`, and (c) per-provider `allow_insecure_http=true`.
- **Private/loopback networks denied by default:** requires both `allow_private_network=true` on the provider and explicit host or CIDR allowlisting (`SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS` / `SENTINEL_TRUSTED_PRIVATE_PROVIDER_CIDRS`).
- **Unconditional metadata/link-local denial:** `169.254.0.0/16`, `fe80::/10`, `0.0.0.0/8`, multicast, and unspecified addresses are never allowed regardless of configuration.
- **DNS-rebinding mitigation:** `resolve_and_validate_custom_endpoint()` resolves DNS, validates every returned IP, pins the outbound request URL to the validated IP literal, sets the original `Host` header, and passes `extensions={"sni_hostname": original_host}` for HTTPS TLS verification.
- **Redirect blocking & strict custom headers:** `follow_redirects=False` (HTTP 3xx raises `SecurityError`), and custom headers reject CRLF injection and hop-by-hop/auth-override header names (`Host`, `Authorization`, `Proxy-Authorization`, `Cookie`, `Transfer-Encoding`, `Content-Length`, `X-Forwarded-*`).
- **Zero plaintext API keys in `custom_providers`:** Custom API keys resolve exclusively via `ExternalCredentialResolver` (`SENTINEL_CUSTOM_PROVIDER_<ID>_API_KEY` or secret file) or the opt-in AES-256-GCM `VaultCredentialResolver`. Optional API keys (`requires_api_key=False`) are supported for unauthenticated local runtimes like Ollama.

### 4. SQLite Single-Writer Concurrency Hardening
- Execute `PRAGMA journal_mode = WAL` **once** at engine creation via `engine.raw_connection()` outside any transaction rather than per `NullPool` connection.
- Use `BEGIN IMMEDIATE` (`DatabaseManager.immediate_transaction()`) for standalone write paths (`UsageAndPricingService.record_usage()`, `AuditService.record()`, and debounced `AuthService` `last_used_at` updates), keeping API-key verification lookup strictly read-only so concurrent bursts never trigger SQLite read-to-write lock-upgrade `SQLITE_BUSY` errors.

## Consequences

- **Positive:** All six provider families share one unified auth, credential, rate-limit, atomic-budget, usage, routing, observability, and audit pipeline with zero duplicated business logic; concurrent HTTP bursts serialize cleanly under SQLite WAL.
- **Residual Risks / Trade-offs:** Enabling `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=true` or private CIDRs intentionally expands the gateway's reachable network surface to administrator-allowlisted local/private services; operators must scope allowlists narrowly to exact hostnames/CIDRs and keep admin credentials strictly protected.
