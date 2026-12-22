#!/usr/bin/env bash
# cURL integration example for LLM Sentinel Gateway.
#
# Demonstrates:
#   - Listing permitted models via GET /v1/models
#   - Normal completion with HTTP status + error-envelope handling
#   - SSE streaming completion via POST /v1/chat/completions (stream=true)
#
# Usage:
#   SENTINEL_BASE_URL="http://127.0.0.1:8000" \
#   SENTINEL_API_KEY="sgw_..." \
#   SENTINEL_MODEL="openai:gpt-4.1-mini" \
#   bash examples/curl_examples.sh

set -euo pipefail

BASE_URL="${SENTINEL_BASE_URL:-http://127.0.0.1:8000}"
BASE_URL="${BASE_URL%/}"
API_KEY="${SENTINEL_API_KEY:?Set SENTINEL_API_KEY=sgw_... before running}"
MODEL="${SENTINEL_MODEL:-openai:gpt-4.1-mini}"

TMP_BODY="$(mktemp)"
trap 'rm -f "$TMP_BODY"' EXIT

echo "1. GET ${BASE_URL}/v1/models"
curl -fsS "${BASE_URL}/v1/models" \
  -H "Authorization: Bearer ${API_KEY}" | jq '.data | map({id, owned_by})'

echo "2. POST ${BASE_URL}/v1/chat/completions (non-streaming)"
HTTP_STATUS=$(curl -sS -o "$TMP_BODY" -w "%{http_code}" \
  -X POST "${BASE_URL}/v1/chat/completions" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d "$(jq -n --arg model "$MODEL" '{
    model: $model,
    messages: [
      {role: "system", content: "Reply concisely."},
      {role: "user", content: "Say hello from LLM Sentinel Gateway."}
    ],
    max_tokens: 64,
    stream: false
  }')")

if [ "$HTTP_STATUS" -ne 200 ]; then
  echo "Gateway returned HTTP ${HTTP_STATUS}:" >&2
  jq '.' "$TMP_BODY" >&2 || cat "$TMP_BODY" >&2
  exit 1
fi
jq '{model, reply: .choices[0].message.content, usage, sentinel}' "$TMP_BODY"

echo "3. POST ${BASE_URL}/v1/chat/completions (SSE streaming)"
curl -fsS -N -X POST "${BASE_URL}/v1/chat/completions" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d "$(jq -n --arg model "$MODEL" '{
    model: $model,
    messages: [{role: "user", content: "Count from 1 to 3."}],
    max_tokens: 64,
    stream: true
  }')"
echo
