# Getting Started — LLM Sentinel Gateway

This guide walks a developer from a fresh clone to a running gateway, a scoped client API key, registered pricing and budget limits, and a verified first chat completion request—without needing outside help.

---

## 1. Prerequisites

### Local installation (`uv`)
- **Python 3.12+**
- **[`uv`](https://docs.astral.sh/uv/)** (reproducible lockfile installs)
- **`curl` and `jq`** (macOS/Linux) or **PowerShell** (Windows)

### Containerized installation (Docker)
- **Docker** and **Docker Compose** (v2+)

---

## 2. Option A — Local Installation with `uv`

### Step 1: Clone and install locked dependencies

```bash
git clone <repository-url> llm-sentinel-gateway
cd llm-sentinel-gateway
uv sync --frozen --dev
```

### Step 2: Create `.env` and set required secrets

Copy [`.env.example`](../../.env.example) to `.env` and populate strong random values for `SENTINEL_ADMIN_API_KEY` and `SENTINEL_API_KEY_PEPPER`:

**Linux / macOS:**
```bash
cp .env.example .env
chmod 600 .env
python3 -c "import secrets; print('SENTINEL_ADMIN_API_KEY=' + secrets.token_urlsafe(32)); print('SENTINEL_API_KEY_PEPPER=' + secrets.token_urlsafe(32))"
```

**Windows (PowerShell):**
```powershell
Copy-Item .env.example .env
python -c "import secrets; print('SENTINEL_ADMIN_API_KEY=' + secrets.token_urlsafe(32)); print('SENTINEL_API_KEY_PEPPER=' + secrets.token_urlsafe(32))"
```

Paste the generated values into `.env`. Never commit `.env` to Git.

> **Important (`.env` vs process environment):** Pydantic Settings reads `SENTINEL_*` settings from `.env`, whereas [`ExternalCredentialResolver`](../../src/sentinel/modules/credentials/external.py) reads provider API keys (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `SENTINEL_CUSTOM_PROVIDER_<ID>_API_KEY`) from the **process environment** (`os.environ`) or mounted secret files (`SENTINEL_EXTERNAL_SECRETS_DIR`). When running locally with `uv`, export your provider key(s) in the shell before launching the gateway (or use Docker Compose, which injects `.env` into the container environment).

### Step 3: Initialize the SQLite database with Alembic migrations

Create the `data/` directory and run all migrations (`0001` through `0006`):

**Linux / macOS:**
```bash
mkdir -p data
uv run alembic upgrade head
uv run alembic current
```

**Windows (PowerShell):**
```powershell
New-Item -ItemType Directory -Force -Path data | Out-Null
uv run alembic upgrade head
uv run alembic current
```

Expected output:
```text
0006_custom_providers (head)
```

*(If you set a non-default `SENTINEL_DATABASE_URL` in `.env`, export `SENTINEL_DATABASE_URL` in your shell before running `uv run alembic upgrade head` so Alembic migrates the same database file.)*

### Step 4: Export a provider key and start the gateway

**Linux / macOS:**
```bash
export OPENAI_API_KEY="your-openai-key"   # or GEMINI_API_KEY / ANTHROPIC_API_KEY / OPENROUTER_API_KEY / custom
uv run sentinel-gateway
```

**Windows (PowerShell):**
```powershell
$env:OPENAI_API_KEY = "your-openai-key"
uv run sentinel-gateway
```

> **Single-worker constraint:** `sentinel-gateway` launches `uvicorn --workers 1` bound to `127.0.0.1:8000` by default. SQLite persistence requires a single gateway worker process.

---

## 3. Option B — Docker Compose Setup

```bash
cp .env.example .env
# Edit .env: set SENTINEL_ADMIN_API_KEY, SENTINEL_API_KEY_PEPPER, and at least one provider key
docker compose up --build -d
docker compose ps
```

What Docker Compose configures automatically:
- Non-root container user `sentinel` (`uid=10001`), `read_only: true` root filesystem, `cap_drop: [ALL]`, and `no-new-privileges:true`.
- Persistent Docker volume `sentinel_data` mounted at `/data` (`SENTINEL_DATABASE_URL=sqlite:////data/sentinel.db`).
- Automatic `alembic upgrade head` on startup via [`scripts/docker-entrypoint.sh`](../../scripts/docker-entrypoint.sh).
- Built-in container healthcheck against `http://127.0.0.1:8000/ready`.
- All `.env` keys (including provider keys like `OPENAI_API_KEY`) injected into the container environment.

Stop and inspect logs:
```bash
docker compose logs -f sentinel-gateway
docker compose down          # keeps SQLite volume
# docker compose down -v     # destroys SQLite volume
```

---

## 4. Verify Health, Readiness, and Swagger Docs

In a second terminal:

```bash
curl -fsS http://127.0.0.1:8000/health && echo
curl -fsS http://127.0.0.1:8000/ready && echo
```

Expected responses:
```json
{"status":"ok","version":"0.1.0"}
{"status":"ready","version":"0.1.0","checks":{"database":"ok"}}
```

Interactive OpenAPI docs are available in non-production environments (`SENTINEL_ENV != production`) at:
- `http://127.0.0.1:8000/docs`

*(Note: `/` intentionally returns `404`, and `/redoc` is disabled.)*

---

## 5. Bootstrap User, Gateway API Key, Pricing, Budget, and First Request

All administrative endpoints under `/v1/admin/*` require `X-Admin-Key: <SENTINEL_ADMIN_API_KEY>`. Client API keys (`sgw_...`) are strictly rejected on admin routes.

### Bash (`curl` + `jq`)

```bash
export BASE_URL="http://127.0.0.1:8000"
export SENTINEL_ADMIN_API_KEY="your-admin-key-from-.env"

# 1. Create a logical gateway user
USER_ID=$(curl -fsS -X POST "$BASE_URL/v1/admin/users" \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"dev-app","email":"dev@example.com"}' | jq -r '.id')

# 2. Issue a scoped gateway API key (raw secret is returned ONCE)
KEY_JSON=$(curl -fsS -X POST "$BASE_URL/v1/admin/api-keys" \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"user_id\":\"$USER_ID\",\"name\":\"app-key\",\"rate_limit_rpm\":60,\"max_concurrency\":10}")

export SENTINEL_API_KEY=$(echo "$KEY_JSON" | jq -r '.api_key')
KEY_ID=$(echo "$KEY_JSON" | jq -r '.metadata.id')

# 3. Register immutable versioned pricing (required: unknown pricing fails closed with 422)
#    Units: micro-USD per 1,000,000 tokens (1 USD = 1,000,000 micro-USD).
#    Replace with verified current rates from your provider's pricing page.
curl -fsS -X POST "$BASE_URL/v1/admin/pricing" \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "openai",
    "model_id": "gpt-4.1-mini",
    "input_price_per_million_micro_usd": 400000,
    "output_price_per_million_micro_usd": 1600000,
    "source": "operator-verified-snapshot"
  }' | jq '{id, provider, model_id, version}'

# 4. Create a daily budget policy (e.g., $1.00/day = 1,000,000 micro-USD)
BUDGET_ID=$(curl -fsS -X POST "$BASE_URL/v1/admin/budgets" \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{
    \"name\": \"Dev Daily Cap\",
    \"scope\": \"api_key\",
    \"scope_id\": \"$KEY_ID\",
    \"period\": \"daily\",
    \"limit_micro_usd\": 1000000
  }" | jq -r '.id')

# 5. List permitted models using the client key
curl -fsS "$BASE_URL/v1/models" \
  -H "Authorization: Bearer $SENTINEL_API_KEY" | jq '.data | map({id, owned_by})'

# 6. Send your first chat completion through the gateway
curl -fsS -X POST "$BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $SENTINEL_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "openai:gpt-4.1-mini",
    "messages": [{"role": "user", "content": "Reply with one word: pong"}],
    "max_tokens": 32
  }' | jq '{model, reply: .choices[0].message.content, usage, sentinel}'

# 7. Verify settled budget and recorded usage
curl -fsS "$BASE_URL/v1/admin/budgets/$BUDGET_ID/status" \
  -H "X-Admin-Key: $SENTINEL_ADMIN_API_KEY" | jq '{committed_micro_usd, remaining_micro_usd}'
```

### Windows (PowerShell)

```powershell
$BASE = "http://127.0.0.1:8000"
$ADMIN_HEADERS = @{ "X-Admin-Key" = "your-admin-key-from-.env" }

$user = Invoke-RestMethod -Method Post -Uri "$BASE/v1/admin/users" `
  -Headers $ADMIN_HEADERS -ContentType "application/json" `
  -Body (@{ name = "dev-app" } | ConvertTo-Json)

$keyResp = Invoke-RestMethod -Method Post -Uri "$BASE/v1/admin/api-keys" `
  -Headers $ADMIN_HEADERS -ContentType "application/json" `
  -Body (@{ user_id = $user.id; name = "app-key" } | ConvertTo-Json)

$env:SENTINEL_API_KEY = $keyResp.api_key
$CLIENT_HEADERS = @{ "Authorization" = "Bearer $($env:SENTINEL_API_KEY)" }

Invoke-RestMethod -Method Post -Uri "$BASE/v1/admin/pricing" `
  -Headers $ADMIN_HEADERS -ContentType "application/json" `
  -Body (@{
    provider = "openai"; model_id = "gpt-4.1-mini"
    input_price_per_million_micro_usd = 400000
    output_price_per_million_micro_usd = 1600000
    source = "operator-verified-snapshot"
  } | ConvertTo-Json)

Invoke-RestMethod -Method Post -Uri "$BASE/v1/admin/budgets" `
  -Headers $ADMIN_HEADERS -ContentType "application/json" `
  -Body (@{
    name = "Dev Daily Cap"; scope = "api_key"; scope_id = $keyResp.metadata.id
    period = "daily"; limit_micro_usd = 1000000
  } | ConvertTo-Json)

Invoke-RestMethod -Method Post -Uri "$BASE/v1/chat/completions" `
  -Headers $CLIENT_HEADERS -ContentType "application/json" `
  -Body (@{
    model = "openai:gpt-4.1-mini"
    messages = @(@{ role = "user"; content = "Reply with one word: pong" })
    max_tokens = 32
  } | ConvertTo-Json -Depth 5) | ConvertTo-Json -Depth 6
```

---

## 6. Verify Locally Without Paying Any Provider

You can verify the full gateway stack (migrations, live Uvicorn process, auth, pricing, atomic budget reservations, concurrency burst, fallback, streaming, and all six provider adapters) with zero paid API calls:

```bash
uv run pytest -m "not live"
uv run python scripts/verify_e2e_terminal.py
```

---

## Next Steps

- Configure specific providers → [Provider Setup Guide](PROVIDER_SETUP.md)
- Wire your Python, Node.js, Laravel/PHP, or cURL app → [Integration Guide](INTEGRATION_GUIDE.md)
- Migrate an existing codebase using an AI coding agent → [AI Agent Integration Guide](AI_AGENT_INTEGRATION.md)
- Understand budget accounting & reservations → [Budget Accounting](../BUDGET_ACCOUNTING.md)
- Fix common setup errors → [Troubleshooting Guide](TROUBLESHOOTING.md)
