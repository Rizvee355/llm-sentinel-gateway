# Reddit Technical Post Draft — r/selfhosted & r/LocalLLaMA (Do Not Publish Without Manual Review)

**Suggested Subreddits:** `r/selfhosted`, `r/LocalLLaMA`, `r/Python`

**Title:**
I built an open-source (Apache-2.0) self-hosted BYOK LLM gateway on FastAPI + single-file SQLite with atomic micro-USD budget reservations and SSRF-hardened custom providers

**Body:**

I wanted a lightweight self-hosted LLM gateway for my own projects and small-team setups without spinning up PostgreSQL + Redis or hitting enterprise paywalls for audit logs and credential encryption.

**Repository:** https://github.com/Rizvee355/llm-sentinel-gateway  
**Docs:** https://rizvee355.github.io/llm-sentinel-gateway/  
**License:** Apache-2.0

### What it does
- **One self-hosted control plane, zero external DB/cache:** Python 3.12, FastAPI, SQLAlchemy 2.x, Alembic, single-file SQLite (WAL + `BEGIN IMMEDIATE`).
- **OpenAI & Anthropic ingress:** Exposes both `POST /v1/chat/completions` and `POST /v1/messages` (sync & SSE streaming) with `tool_calls`/`tool_use` normalization across OpenAI, Anthropic, OpenRouter, and opt-in custom OpenAI-compatible servers (Gemini and Bedrock also supported for text chat).
- **BYOK credential isolation:** Apps only see scoped `sgw_...` keys (HMAC-SHA256 hashed in SQLite). Provider keys stay in mounted secret files, gateway env vars, AWS IAM, or an opt-in AES-256-GCM vault with external master keys and row-level AAD binding.
- **Atomic pre-dispatch budgets:** Integer `micro-USD` accounting (`1 USD = 1,000,000 micro-USD`), versioned pricing snapshots (missing pricing fails closed with `422`), and SQLite `BEGIN IMMEDIATE` reservations that prevent concurrent request bursts from blowing past daily/monthly/per-request limits. Post-dispatch timeouts and mid-stream disconnects hold the reservation as `unknown_outcome` instead of zeroing it out.
- **Safe local Ollama / vLLM support:** Custom OpenAI-compatible providers block private IPs, HTTP redirects, and cloud metadata by default, and pin outbound TCP connections to resolved IPs (`Host` + TLS `sni_hostname`). Connecting local `http://127.0.0.1:11434/v1` requires explicit admin allowlisting.
- **Hardened container:** Non-root (`uid=10001`), `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`.

### Honest limitations (read before trying)
- **Single-instance, single-worker (`--workers 1`) only** — if you need multi-replica high-RPS clustering, look at Go/Rust gateways like Bifrost or agentgateway, or LiteLLM with Postgres.
- **No multimodal media blocks yet** (images/audio/PDFs return `400 multimodal_unsupported`).
- **No web admin UI** — REST API (`/v1/admin/*`) + FastAPI Swagger `/docs`.
- **Gateway budgets are admission controls, not hard upstream provider billing caps** — still set alerts in your provider console.

You can test the full lifecycle locally with zero API spend (`uv run python scripts/verify_e2e_terminal.py`). Feedback and security critiques welcome!
