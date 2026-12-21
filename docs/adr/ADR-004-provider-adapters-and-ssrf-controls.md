# ADR-004: Provider Adapter Transport, Timeout Classification, and SSRF Controls

- **Status:** Accepted
- **Date:** 2026-12-21

## Context

LLM Sentinel Gateway must integrate three heterogeneous providers (Google Gemini, OpenRouter, and AWS Bedrock) while preserving strict security and accounting invariants:
1. Defend against SSRF by disallowing arbitrary caller-supplied URLs or unsafe HTTP redirects.
2. Accurately distinguish **pre-dispatch failures** (connect timeout, DNS/TCP connect error, auth 401/403 before execution) from **post-dispatch / ambiguous failures** (read timeout, broken stream mid-response) so budget reservations are never blindly released after an upstream provider may have incurred charges.
3. Support AWS Bedrock via standard IAM role / default AWS credential chains without requiring static long-lived secrets.

## Decision

1. **Google Gemini (`GeminiAdapter`):** Uses `httpx.AsyncClient` directly against the official Gemini Developer API v1beta REST endpoints (`https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` and `:streamGenerateContent?alt=sse`) with:
   - API key transmitted solely in the `x-goog-api-key` header (never in URL query strings).
   - `follow_redirects=False` and strict hostname allowlisting (`generativelanguage.googleapis.com`).
   - Strict model identifier regex validation preventing URL path traversal.
   - Direct separation of `httpx.ConnectTimeout`/`ConnectError` (`dispatch_confirmed=False`) from `httpx.ReadTimeout`/`WriteTimeout`/`RemoteProtocolError` (`dispatch_confirmed=True`).
2. **OpenRouter (`OpenRouterAdapter`):** Uses `httpx.AsyncClient` against `https://openrouter.ai/api/v1/chat/completions` with Bearer authentication, `follow_redirects=False`, host allowlisting (`openrouter.ai`), full preservation of `provider/model` slugs and OpenRouter routing extensions, and mid-stream error handling.
3. **AWS Bedrock (`BedrockAdapter`):** Uses the official `boto3` `bedrock-runtime` `converse` and `converse_stream` APIs executed via `asyncio.to_thread` with SigV4 request signing, standard AWS IAM credential chain support, and explicit AWS region validation.

## Consequences

- Deterministic, testable contract suites using `respx` (for Gemini and OpenRouter) and controlled `botocore` stubs (for AWS Bedrock) without live network calls or billing risk.
- Clear accounting separation between pre-dispatch and post-dispatch timeouts across all three adapters.
