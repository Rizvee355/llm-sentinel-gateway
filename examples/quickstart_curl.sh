#!/usr/bin/env bash
# Sanitized end-to-end quickstart script using curl.
# Prerequisites: gateway running locally at http://127.0.0.1:8000 with SENTINEL_ADMIN_API_KEY
# and at least one provider key (e.g. GEMINI_API_KEY) configured in your local environment.

set -euo pipefail

BASE_URL="${SENTINEL_BASE_URL:-http://127.0.0.1:8000}"
ADMIN_KEY="${SENTINEL_ADMIN_API_KEY:?Set SENTINEL_ADMIN_API_KEY before running}"

echo "1. Checking readiness..."
curl -fsS "${BASE_URL}/ready" && echo

echo "2. Creating gateway user..."
USER_ID=$(curl -fsS -X POST "${BASE_URL}/v1/admin/users" \
  -H "X-Admin-Key: ${ADMIN_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"name": "Quickstart Developer"}' | jq -r '.id')
echo "Created user: ${USER_ID}"

echo "3. Issuing scoped client API key..."
KEY_JSON=$(curl -fsS -X POST "${BASE_URL}/v1/admin/api-keys" \
  -H "X-Admin-Key: ${ADMIN_KEY}" \
  -H "Content-Type: application/json" \
  -d "{\"user_id\": \"${USER_ID}\", \"name\": \"local-dev-key\"}")
CLIENT_KEY=$(echo "${KEY_JSON}" | jq -r '.api_key')
KEY_ID=$(echo "${KEY_JSON}" | jq -r '.metadata.id')
echo "Issued key ID: ${KEY_ID} (secret kept in variable only)"

echo "4. Registering versioned pricing snapshot for gemini-2.5-flash (example micro-USD rates)..."
curl -fsS -X POST "${BASE_URL}/v1/admin/pricing" \
  -H "X-Admin-Key: ${ADMIN_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "gemini",
    "model_id": "gemini-2.5-flash",
    "input_price_per_million_micro_usd": 150000,
    "output_price_per_million_micro_usd": 600000,
    "source": "operator-verified-local-snapshot"
  }' >/dev/null

echo "5. Creating a $0.50 daily API-key budget (500,000 micro-USD)..."
BUDGET_ID=$(curl -fsS -X POST "${BASE_URL}/v1/admin/budgets" \
  -H "X-Admin-Key: ${ADMIN_KEY}" \
  -H "Content-Type: application/json" \
  -d "{
    \"name\": \"Dev Daily Cap\",
    \"scope\": \"api_key\",
    \"scope_id\": \"${KEY_ID}\",
    \"period\": \"daily\",
    \"limit_micro_usd\": 500000
  }" | jq -r '.id')
echo "Created budget: ${BUDGET_ID}"

echo "6. Listing available models with client API key..."
curl -fsS "${BASE_URL}/v1/models" \
  -H "Authorization: Bearer ${CLIENT_KEY}" | jq '.data | map(.id)'

echo "7. Sending OpenAI-compatible chat completion..."
curl -fsS -X POST "${BASE_URL}/v1/chat/completions" \
  -H "Authorization: Bearer ${CLIENT_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gemini-2.5-flash",
    "messages": [{"role": "user", "content": "Reply with one word: pong"}],
    "max_tokens": 32
  }' | jq '{model, content: .choices[0].message.content, usage, sentinel}'
