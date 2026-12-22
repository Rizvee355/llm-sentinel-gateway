# Configuration Reference — LLM Sentinel Gateway

Gateway settings are validated at startup via Pydantic Settings ([`src/sentinel/config.py`](../../src/sentinel/config.py)) using the `SENTINEL_` prefix and `.env` file loading.

> **Important distinction (`.env` vs `os.environ`):**
> - All `SENTINEL_*` settings in the table below are loaded from both `.env` and process environment variables (process env takes precedence).
> - External provider API keys (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `SENTINEL_CUSTOM_PROVIDER_<ID>_API_KEY`) are read by [`ExternalCredentialResolver`](../../src/sentinel/modules/credentials/external.py) directly from `os.environ` (or mounted files in `SENTINEL_EXTERNAL_SECRETS_DIR`), **not** parsed from `.env` by Pydantic Settings. Export them in your shell for local `uv` runs, or use Docker Compose `env_file: .env`.

---

## 1. Gateway Settings (`SENTINEL_*`)

| Variable | Type | Default | Validation / Behavior |
| --- | --- | --- | --- |
| `SENTINEL_ENV` | `development \| test \| production` | `development` | Setting `production` disables `/docs`. |
| `SENTINEL_HOST` | `str` | `127.0.0.1` | Bind host (`0.0.0.0` inside Docker). |
| `SENTINEL_PORT` | `int` | `8000` | `1..65535`. |
| `SENTINEL_LOG_LEVEL` | `DEBUG \| INFO \| WARNING \| ERROR \| CRITICAL` | `INFO` | Minimum structured log level. |
| `SENTINEL_LOG_FORMAT` | `json \| console` | `json` | `json` recommended for production/containers. |
| `SENTINEL_LOG_PROMPT_CONTENT` | `bool` | `false` | Prompts are redacted by default; never enable without strict retention controls. |
| `SENTINEL_DATABASE_URL` | `str` | `sqlite:///./data/sentinel.db` | Must start with `sqlite:///` or equal `sqlite:///:memory:`. |
| `SENTINEL_SQLITE_BUSY_TIMEOUT_MS` | `int` | `5000` | `100..60000` ms lock wait timeout on `BEGIN IMMEDIATE` writes. |
| `SENTINEL_SQLITE_WAL_MODE` | `bool` | `true` | Applies `PRAGMA journal_mode = WAL` once at startup and `synchronous = NORMAL` for file-backed DBs. |
| `SENTINEL_ADMIN_API_KEY` | `SecretStr \| None` | `None` | Required to access `/v1/admin/*`; admin endpoints fail closed (`401`) if unset. |
| `SENTINEL_API_KEY_PEPPER` | `SecretStr \| None` | `None` | Server-side pepper for HMAC-SHA256 client API key hashing (generate 32+ random bytes). |
| `SENTINEL_CREDENTIAL_MODE` | `external \| vault` | `external` | `external` (default) or `vault` (opt-in AES-256-GCM encrypted SQLite vault). |
| `SENTINEL_EXTERNAL_SECRETS_DIR` | `Path \| None` | `None` | Optional mounted secret directory (e.g., `/run/secrets`) checked before `os.environ` in `external` mode. |
| `SENTINEL_VAULT_MASTER_KEYS_JSON` | `SecretStr \| None` | `None` | Required when `SENTINEL_CREDENTIAL_MODE=vault`. JSON map `{"v1": "<base64-32-byte-key>"}`. |
| `SENTINEL_VAULT_ACTIVE_KEY_VERSION` | `str` | `v1` | Must exist as a key in `SENTINEL_VAULT_MASTER_KEYS_JSON` when vault mode is enabled. |
| `SENTINEL_OPENROUTER_SITE_URL` | `str` | `https://localhost` | Sent in OpenRouter `HTTP-Referer` header. |
| `SENTINEL_OPENROUTER_APP_NAME` | `str` | `llm-sentinel-gateway` | Sent in OpenRouter `X-Title` header. |
| `SENTINEL_BEDROCK_REGION` | `str` | `us-east-1` | Default AWS region for Bedrock (`AWS_REGION` overrides if set). |
| `SENTINEL_BEDROCK_PROFILE` | `str \| None` | `None` | Optional AWS profile name (`AWS_PROFILE` overrides if set). |
| `SENTINEL_OPENAI_ORGANIZATION` | `str \| None` | `None` | Optional `OpenAI-Organization` header. |
| `SENTINEL_OPENAI_PROJECT` | `str \| None` | `None` | Optional `OpenAI-Project` header. |
| `SENTINEL_ANTHROPIC_API_VERSION` | `str` | `2023-06-01` | Sent in Anthropic `anthropic-version` header. |
| `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS` | `bool` | `false` | Master opt-in required to allow plain `http://` custom providers on allowlisted local hosts. |
| `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS` | `list[str]` | `[]` | JSON list of exact trusted local hostnames/loopback IPs (e.g., `["localhost","127.0.0.1"]`). |
| `SENTINEL_TRUSTED_PRIVATE_PROVIDER_CIDRS` | `list[str]` | `[]` | JSON list of explicitly allowlisted private CIDRs for custom providers (metadata/link-local always denied). |
| `SENTINEL_MAX_REQUEST_BODY_BYTES` | `int` | `1048576` | `1024..10485760` bytes (1 MiB default). Enforced in middleware (`413`). |
| `SENTINEL_MAX_OUTPUT_TOKENS_CEILING` | `int` | `8192` | `1..131072`. Hard cap on client-requested `max_tokens` / `max_completion_tokens`. |
| `SENTINEL_DEFAULT_MAX_OUTPUT_TOKENS` | `int` | `1024` | `1..131072`, must be `<= SENTINEL_MAX_OUTPUT_TOKENS_CEILING`. |
| `SENTINEL_DEFAULT_PROVIDER_TIMEOUT_SECONDS` | `float` | `30.0` | `(0.1..300.0]`, must be `<= SENTINEL_MAX_TOTAL_REQUEST_TIMEOUT_SECONDS`. |
| `SENTINEL_MAX_TOTAL_REQUEST_TIMEOUT_SECONDS` | `float` | `60.0` | `(0.1..600.0]`. Total wall-clock deadline across retries and fallback attempts. |
| `SENTINEL_DEFAULT_RATE_LIMIT_RPM` | `int` | `60` | `1..100000`. Default per-key requests per minute (can be overridden per key). |
| `SENTINEL_DEFAULT_MAX_CONCURRENCY` | `int` | `10` | `1..1000`. Default per-key max concurrent in-flight requests. |
| `SENTINEL_CORS_ALLOWED_ORIGINS` | `list[str]` | `[]` | JSON list of allowed origins; CORS middleware is disabled when empty. |
| `SENTINEL_OTEL_ENABLED` | `bool` | `false` | Opt-in OpenTelemetry `TracerProvider` initialization (with redacted span attributes). |
| `SENTINEL_OTEL_SERVICE_NAME` | `str` | `llm-sentinel-gateway` | OpenTelemetry service name. |

---

## 2. Startup Cross-Field Invariants

The gateway refuses to start if any of the following fail:
- `SENTINEL_DATABASE_URL` is not a `sqlite:///` URL.
- `SENTINEL_DEFAULT_MAX_OUTPUT_TOKENS > SENTINEL_MAX_OUTPUT_TOKENS_CEILING`.
- `SENTINEL_DEFAULT_PROVIDER_TIMEOUT_SECONDS > SENTINEL_MAX_TOTAL_REQUEST_TIMEOUT_SECONDS`.
- `SENTINEL_CREDENTIAL_MODE=vault` without valid `SENTINEL_VAULT_MASTER_KEYS_JSON` containing `SENTINEL_VAULT_ACTIVE_KEY_VERSION` (vault mode never downgrades to plaintext).

---

## 3. External Provider Credentials (`os.environ` or Mounted Secret Files)

| Provider | Environment Variable | Mounted Secret File (`SENTINEL_EXTERNAL_SECRETS_DIR`) |
| --- | --- | --- |
| `gemini` | `GEMINI_API_KEY` | `gemini_api_key` |
| `openrouter` | `OPENROUTER_API_KEY` | `openrouter_api_key` |
| `bedrock` | AWS default credential chain (`AWS_REGION`, IAM role, `AWS_PROFILE`, AWS env vars) | N/A (IAM chain or vault) |
| `openai` | `OPENAI_API_KEY` | `openai_api_key` |
| `anthropic` | `ANTHROPIC_API_KEY` | `anthropic_api_key` |
| Custom (`<provider_id>`) | `SENTINEL_CUSTOM_PROVIDER_<UPPER_SNAKE_ID>_API_KEY` | `<lower_snake_id>_api_key` |

See [`.env.example`](../../.env.example) for a complete template and [Credential Vault Guide](../security/CREDENTIAL_VAULT_GUIDE.md) for opt-in AES-256-GCM vault configuration.
