# Show HN Draft — LLM Sentinel Gateway (Do Not Publish Without Manual Review)

**Title:**
Show HN: LLM Sentinel Gateway – Self-hosted BYOK LLM gateway with SQLite atomic micro-USD budgets

**URL:**
https://github.com/Rizvee355/llm-sentinel-gateway

**First Comment (Author Context):**

Hi HN — I built LLM Sentinel Gateway (Apache-2.0, Python 3.12 / FastAPI / SQLite) because I wanted a self-hosted, zero-infra BYOK gateway where pre-dispatch spend admission, audit logs, and credential hardening didn't require running PostgreSQL + Redis or paying for an Enterprise tier.

What makes the engineering interesting (and where it draws hard boundaries):

1. **Atomic pre-dispatch reservations in integer `micro-USD` (`1 USD = 1,000,000 micro-USD`):** Before dispatching any upstream request, Sentinel opens a SQLite `BEGIN IMMEDIATE` transaction, looks up an immutable versioned pricing snapshot (unknown pricing fails closed with `422`, never `$0`), reserves a conservative upper-bound estimate across `global`, `user`, and `api_key` caps (`daily`, `monthly`, `per_request`), and only then resolves provider credentials and calls the upstream API. Under a 16-way concurrent HTTP burst against a tight cap, SQLite serializes admission so overspending is blocked before dispatch (`402` never triggers fallback).
2. **Conservative `unknown_outcome` accounting:** If an upstream read times out after dispatch, a client disconnects mid-stream before final usage arrives, or a custom endpoint omits token usage, Sentinel does not silently release the reservation back to `$0`—it holds the reserved amount as `unknown_outcome` so ambiguous spend cannot reopen budget headroom.
3. **Dual ingress + `tool_calls`:** Supports both OpenAI `POST /v1/chat/completions` and Anthropic `POST /v1/messages` (`x-api-key` or `Bearer`) across Gemini, OpenRouter, AWS Bedrock, OpenAI, Anthropic, and custom OpenAI-compatible endpoints (like local Ollama/vLLM). Custom endpoints enforce per-request DNS validation, IP-pinned outbound URLs (`Host` + TLS `sni_hostname`), redirect blocking, and triple-gated local HTTP opt-in to defend against SSRF / DNS rebinding.
4. **Honest limitations:** Single-instance, single-worker (`--workers 1`) SQLite only; no web admin UI; multimodal media blocks (`image`, `audio`, `document`) are explicitly rejected (`400`); gateway budgets are admission controls, not a hard substitute for upstream provider billing alerts; and there is no third-party penetration test.

If you want to run the live-process end-to-end verification locally (zero paid provider spend, exercises real Uvicorn + loopback mock upstreams + 16-way concurrent race + 429 fallback vs 401 isolation):

```bash
uv sync --frozen --dev
uv run python scripts/verify_e2e_terminal.py
```

Happy to hear critiques on the SQLite `BEGIN IMMEDIATE` reservation model, SSRF IP-pinning trade-offs, or where the single-instance design breaks down for your workloads.
