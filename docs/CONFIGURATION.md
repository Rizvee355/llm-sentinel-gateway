# Configuration Reference — LLM Sentinel Gateway

Configuration is validated at startup via Pydantic Settings (`src/sentinel/config.py`). All gateway settings use the `SENTINEL_` prefix; provider environment variables follow each provider's standard naming.

| Variable | Default | Validation / Notes |
| --- | --- | --- |
| `SENTINEL_ENV` | `development` | `development`, `test`, or `production`. Setting `production` disables `/docs`. |
| `SENTINEL_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` inside Docker). |
| `SENTINEL_PORT` | `8000` | `1..65535`. |
| `SENTINEL_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`. |
| `SENTINEL_LOG_FORMAT` | `json` | `json` (recommended) or `console`. |
| `SENTINEL_LOG_PROMPT_CONTENT` | `false` | Prompts are redacted by default. Only enable with explicit retention controls. |
| `SENTINEL_DATABASE_URL` | `sqlite:///./data/sentinel.db` | Must be a `sqlite:///` URL in single-instance SQLite releases. |
| `SENTINEL_SQLITE_BUSY_TIMEOUT_MS` | `5000` | `100..60000` ms. Controls SQLite lock wait under concurrent writes. |
| `SENTINEL_SQLITE_WAL_MODE` | `true` | Enables SQLite WAL (initialized once at startup) + `synchronous=NORMAL` for file-backed DBs. |
| `SENTINEL_ADMIN_API_KEY` | `None` | `SecretStr`. Required to unlock `/v1/admin/*`; fails closed when unset. |
| `SENTINEL_API_KEY_PEPPER` | `None` | `SecretStr`. Strongly recommended 32+ byte random pepper for client API key HMAC hashing. |
| `SENTINEL_CREDENTIAL_MODE` | `external` | `external` (default) or `vault` (opt-in AES-256-GCM encrypted SQLite vault). |
| `SENTINEL_EXTERNAL_SECRETS_DIR` | `None` | Optional mounted secret directory (e.g. `/run/secrets`) checked before env vars in `external` mode. |
| `SENTINEL_VAULT_MASTER_KEYS_JSON` | `None` | `SecretStr`. Required when `credential_mode=vault`. JSON map `{"v1": "<base64-32-byte-key>"}`. |
| `SENTINEL_VAULT_ACTIVE_KEY_VERSION` | `v1` | Must exist in `SENTINEL_VAULT_MASTER_KEYS_JSON` when vault mode is enabled. |
| `SENTINEL_OPENROUTER_SITE_URL` | `https://localhost` | Sent in OpenRouter `HTTP-Referer` header. |
| `SENTINEL_OPENROUTER_APP_NAME` | `llm-sentinel-gateway` | Sent in OpenRouter `X-Title` header. |
| `SENTINEL_BEDROCK_REGION` | `us-east-1` | Default AWS region for Bedrock Runtime (`AWS_REGION` overrides if set). |
| `SENTINEL_BEDROCK_PROFILE` | `None` | Optional AWS CLI profile name for default credential chain. |
| `SENTINEL_OPENAI_ORGANIZATION` | `None` | Optional `OpenAI-Organization` header for native OpenAI requests. |
| `SENTINEL_OPENAI_PROJECT` | `None` | Optional `OpenAI-Project` header for native OpenAI requests. |
| `SENTINEL_ANTHROPIC_API_VERSION` | `2023-06-01` | Sent in Anthropic `anthropic-version` header. |
| `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS` | `false` | Master switch required to permit plain `http://` custom providers on allowlisted local hosts. |
| `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS` | `[]` | JSON list of exact hostnames/loopback IPs (e.g. `["localhost","127.0.0.1"]`) trusted for custom providers. |
| `SENTINEL_TRUSTED_PRIVATE_PROVIDER_CIDRS` | `[]` | JSON list of RFC1918/private CIDRs explicitly allowlisted for custom providers (metadata/link-local always blocked). |
| `SENTINEL_MAX_REQUEST_BODY_BYTES` | `1048576` | `1024..10485760` bytes (1 MiB default). Enforced in middleware (`413`). |
| `SENTINEL_MAX_OUTPUT_TOKENS_CEILING` | `8192` | Hard upper cap for requested `max_tokens` / `max_completion_tokens`. |
| `SENTINEL_DEFAULT_MAX_OUTPUT_TOKENS` | `1024` | Applied when client omits `max_tokens` (must be `<= ceiling`). |
| `SENTINEL_DEFAULT_PROVIDER_TIMEOUT_SECONDS` | `30.0` | Per-attempt upstream timeout (`<= max_total_request_timeout_seconds`). |
| `SENTINEL_MAX_TOTAL_REQUEST_TIMEOUT_SECONDS` | `60.0` | Total wall-clock deadline across retries and fallback attempts. |
| `SENTINEL_DEFAULT_RATE_LIMIT_RPM` | `60` | Default per-key sliding-window requests per minute. |
| `SENTINEL_DEFAULT_MAX_CONCURRENCY` | `10` | Default per-key maximum concurrent in-flight requests. |
| `SENTINEL_CORS_ALLOWED_ORIGINS` | `[]` | Restrictive by default (CORS disabled until explicitly configured). |
| `SENTINEL_OTEL_ENABLED` | `false` | Opt-in OpenTelemetry `TracerProvider` initialization. |
| `SENTINEL_OTEL_SERVICE_NAME` | `llm-sentinel-gateway` | Service name attached to OpenTelemetry spans. |

### External Mode Provider Environment Variables & Secret Files

- **Gemini:** `GEMINI_API_KEY` (or file `gemini_api_key` in `SENTINEL_EXTERNAL_SECRETS_DIR`)
- **OpenRouter:** `OPENROUTER_API_KEY` (or file `openrouter_api_key`)
- **AWS Bedrock:** Standard AWS IAM / default credential chain (`AWS_REGION`, IAM role, instance profile, `AWS_PROFILE`, or AWS env vars)
- **OpenAI:** `OPENAI_API_KEY` (or file `openai_api_key`)
- **Anthropic:** `ANTHROPIC_API_KEY` (or file `anthropic_api_key`)
- **Custom OpenAI-Compatible (`<provider_id>`):** `SENTINEL_CUSTOM_PROVIDER_<UPPER_SNAKE_ID>_API_KEY` (or file `<provider_id>_api_key`); optional when the custom provider is configured with `requires_api_key=false`.
