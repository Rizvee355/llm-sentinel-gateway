# Application Integration Guide — LLM Sentinel Gateway

This guide shows how to integrate independent applications into LLM Sentinel Gateway using **Python (OpenAI SDK)**, **Node.js (OpenAI SDK)**, **Laravel / PHP (HTTP Client)**, and **cURL**.

All runnable example files live in [`examples/`](../../examples/).

---

## 1. Critical Endpoint Distinction: Chat Completions vs. Anthropic Messages

Before migrating any application, understand Sentinel's ingress contract:

- **What Sentinel exposes:** An **OpenAI-compatible Chat Completions API** at `POST /v1/chat/completions` and `GET /v1/models`.
- **What Sentinel does NOT expose:** Sentinel does **not** expose a native Anthropic `/v1/messages` ingress endpoint, nor OpenAI's `/v1/responses` or `/v1/embeddings` endpoints.
- **How to call Anthropic models through Sentinel:** Point an OpenAI-compatible client (or HTTP client) at `http://<gateway>/v1/chat/completions` with `"model": "anthropic:claude-sonnet-4-20250514"`. Sentinel translates the request internally into Anthropic's native `POST https://api.anthropic.com/v1/messages` API (extracting `system` prompts, enforcing `user`-first turns, merging SSE usage/cache events) and normalizes the response back into OpenAI Chat Completions format.
- **If your app currently uses `@anthropic-ai/sdk` or `anthropic` Python SDK:** Do **not** merely swap `baseURL` on the Anthropic SDK—the Anthropic SDK sends requests to `/v1/messages`, which returns `404` on Sentinel. Migrate supported text-chat calls to an OpenAI-compatible client targeting `/v1/chat/completions`.

---

## 2. Shared Configuration Contract

In your application's environment (never hardcode secrets in source code):

```bash
SENTINEL_BASE_URL=http://127.0.0.1:8000/v1
SENTINEL_API_KEY=sgw_live_your_gateway_api_key
SENTINEL_MODEL=openai:gpt-4.1-mini
```

**Model selection options:**
- Explicit provider + model: `openai:gpt-4.1-mini`, `anthropic:claude-sonnet-4-20250514`, `gemini:gemini-2.5-flash`, `openrouter:openai/gpt-4o-mini`, `bedrock:amazon.nova-lite-v1:0`, `local-ollama:qwen3:8b`.
- Deterministic routing policy alias (configured via `POST /v1/admin/routing-policies`): e.g. `resilient-chat`.

---

## 3. Python (Official OpenAI SDK)

Install the OpenAI Python SDK in your application (`pip install openai` or `uv add openai`).
Complete runnable script: [`examples/python_openai_sdk.py`](../../examples/python_openai_sdk.py).

```python
import os
import sys
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

client = OpenAI(
    base_url=os.environ.get("SENTINEL_BASE_URL", "http://127.0.0.1:8000/v1"),
    api_key=os.environ["SENTINEL_API_KEY"],
    timeout=30.0,
    max_retries=0,  # Let Sentinel's deterministic routing/retry engine own retries
)
model = os.environ.get("SENTINEL_MODEL", "openai:gpt-4.1-mini")

# 1. Standard (non-streaming) completion
try:
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Explain atomic budget reservations in one sentence."},
        ],
        max_tokens=128,
    )
    print("Reply:", response.choices[0].message.content)
    print("Usage:", response.usage)
except APIStatusError as exc:
    # Handle Sentinel-specific statuses cleanly:
    #   402 -> budget_exceeded (do not retry blindly)
    #   422 -> pricing_unavailable (operator must register pricing)
    #   429 -> rate_limit_exceeded (respect Retry-After header)
    #   400 -> capability_unsupported / validation error
    print(f"Gateway HTTP {exc.status_code}: {exc.body}", file=sys.stderr)
    raise
except (APITimeoutError, APIConnectionError) as exc:
    print(f"Gateway transport error: {exc}", file=sys.stderr)
    raise

# 2. Streaming completion (SSE)
stream = client.chat.completions.create(
    model=model,
    messages=[{"role": "user", "content": "Count from 1 to 3."}],
    max_tokens=64,
    stream=True,
)
for chunk in stream:
    delta = chunk.choices[0].delta.content if chunk.choices else None
    if delta:
        print(delta, end="", flush=True)
print()
```

> **Tip:** Set `max_retries=0` on client SDKs when routing through Sentinel so the gateway—not the client—controls bounded retries and avoids duplicate spend on ambiguous timeouts.

---

## 4. Node.js (Official OpenAI SDK)

Install the OpenAI Node SDK in your application (`npm install openai`).
Complete runnable script: [`examples/node_openai_sdk.mjs`](../../examples/node_openai_sdk.mjs).

```javascript
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: process.env.SENTINEL_BASE_URL ?? "http://127.0.0.1:8000/v1",
  apiKey: process.env.SENTINEL_API_KEY,
  timeout: 30_000,
  maxRetries: 0, // Let Sentinel own deterministic retries & fallback
});

const model = process.env.SENTINEL_MODEL ?? "openai:gpt-4.1-mini";

async function main() {
  // 1. Standard completion
  try {
    const completion = await client.chat.completions.create({
      model,
      messages: [
        { role: "system", content: "Be concise." },
        { role: "user", content: "Explain atomic budget reservations in one sentence." },
      ],
      max_tokens: 128,
    });
    console.log("Reply:", completion.choices[0]?.message?.content);
    console.log("Usage:", completion.usage);
  } catch (err) {
    if (err instanceof OpenAI.APIError) {
      console.error(`Gateway HTTP ${err.status}:`, err.error ?? err.message);
      if (err.status === 402) {
        console.error("Budget exceeded — aborting without retry.");
      }
    }
    throw err;
  }

  // 2. Streaming completion (SSE)
  const stream = await client.chat.completions.create({
    model,
    messages: [{ role: "user", content: "Count from 1 to 3." }],
    max_tokens: 64,
    stream: true,
  });

  for await (const chunk of stream) {
    const token = chunk.choices[0]?.delta?.content;
    if (token) process.stdout.write(token);
  }
  process.stdout.write("\n");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
```

---

## 5. Laravel / PHP (Laravel HTTP Client)

Configure in `config/services.php` (reading exclusively from `.env` — never hardcode secrets):

```php
// config/services.php
'sentinel' => [
    'base_url' => env('SENTINEL_BASE_URL', 'http://127.0.0.1:8000/v1'),
    'api_key'  => env('SENTINEL_API_KEY'),
    'model'    => env('SENTINEL_MODEL', 'openai:gpt-4.1-mini'),
],
```

Service class example (complete file: [`examples/laravel_http_client.php`](../../examples/laravel_http_client.php)):

```php
<?php

namespace App\Services;

use Illuminate\Http\Client\RequestException;
use Illuminate\Support\Facades\Http;
use RuntimeException;

class SentinelGatewayClient
{
    public function chat(array $messages, ?string $model = null, int $maxTokens = 256): array
    {
        $baseUrl = rtrim((string) config('services.sentinel.base_url'), '/');
        $apiKey  = (string) config('services.sentinel.api_key');
        $target  = $model ?? (string) config('services.sentinel.model');

        if ($apiKey === '') {
            throw new RuntimeException('SENTINEL_API_KEY is not configured.');
        }

        $response = Http::baseUrl($baseUrl)
            ->withToken($apiKey)
            ->acceptJson()
            ->timeout(30)
            ->post('/chat/completions', [
                'model'      => $target,
                'messages'   => $messages,
                'max_tokens' => $maxTokens,
                'stream'     => false,
            ]);

        if ($response->status() === 402) {
            throw new RuntimeException('Gateway budget exceeded: ' . $response->json('error.message'));
        }
        if ($response->status() === 429) {
            $retryAfter = $response->header('Retry-After', '60');
            throw new RuntimeException("Gateway rate limit hit; retry after {$retryAfter}s.");
        }
        if ($response->failed()) {
            $code = $response->json('error.code', 'unknown_error');
            $msg  = $response->json('error.message', $response->body());
            throw new RuntimeException("Gateway HTTP {$response->status()} ({$code}): {$msg}");
        }

        return [
            'content'        => $response->json('choices.0.message.content'),
            'usage'          => $response->json('usage'),
            'sentinel'       => $response->json('sentinel'),
            'provider'       => $response->header('X-Sentinel-Provider'),
            'reservation_id' => $response->header('X-Sentinel-Reservation-ID'),
        ];
    }

    /**
     * Stream SSE deltas from Sentinel using Laravel's PSR-7 streaming response.
     *
     * @param callable(string): void $onDelta
     */
    public function streamChat(array $messages, callable $onDelta, ?string $model = null, int $maxTokens = 256): void
    {
        $baseUrl = rtrim((string) config('services.sentinel.base_url'), '/');
        $apiKey  = (string) config('services.sentinel.api_key');
        $target  = $model ?? (string) config('services.sentinel.model');

        $response = Http::baseUrl($baseUrl)
            ->withToken($apiKey)
            ->withOptions(['stream' => true])
            ->timeout(60)
            ->post('/chat/completions', [
                'model'      => $target,
                'messages'   => $messages,
                'max_tokens' => $maxTokens,
                'stream'     => true,
            ]);

        if ($response->failed()) {
            throw new RuntimeException("Gateway stream error HTTP {$response->status()}: {$response->body()}");
        }

        $body = $response->toPsrResponse()->getBody();
        $buffer = '';
        while (! $body->eof()) {
            $buffer .= $body->read(1024);
            while (($pos = strpos($buffer, "\n")) !== false) {
                $line = trim(substr($buffer, 0, $pos));
                $buffer = substr($buffer, $pos + 1);
                if (! str_starts_with($line, 'data: ')) {
                    continue;
                }
                $payload = substr($line, 6);
                if ($payload === '[DONE]') {
                    return;
                }
                $chunk = json_decode($payload, true);
                $delta = $chunk['choices'][0]['delta']['content'] ?? null;
                if (is_string($delta) && $delta !== '') {
                    $onDelta($delta);
                }
            }
        }
    }
}
```

---

## 6. cURL (Normal, Streaming, Models, and Error Handling)

Complete runnable script: [`examples/curl_examples.sh`](../../examples/curl_examples.sh).

```bash
export SENTINEL_BASE_URL="${SENTINEL_BASE_URL:-http://127.0.0.1:8000}"
export SENTINEL_API_KEY="${SENTINEL_API_KEY:?Set SENTINEL_API_KEY=sgw_...}"
export SENTINEL_MODEL="${SENTINEL_MODEL:-openai:gpt-4.1-mini}"

# 1. List permitted models
curl -fsS "$SENTINEL_BASE_URL/v1/models" \
  -H "Authorization: Bearer $SENTINEL_API_KEY" | jq '.data | map({id, owned_by})'

# 2. Normal completion (inspect HTTP status + JSON body safely)
HTTP_STATUS=$(curl -sS -o /tmp/sentinel_resp.json -w "%{http_code}" \
  -X POST "$SENTINEL_BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $SENTINEL_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{
    \"model\": \"$SENTINEL_MODEL\",
    \"messages\": [{\"role\": \"user\", \"content\": \"Reply with one word: pong\"}],
    \"max_tokens\": 32
  }")

if [ "$HTTP_STATUS" -ne 200 ]; then
  echo "Gateway returned HTTP $HTTP_STATUS:" >&2
  jq '.' /tmp/sentinel_resp.json >&2
  exit 1
fi
jq '{reply: .choices[0].message.content, usage, sentinel}' /tmp/sentinel_resp.json

# 3. Streaming completion (SSE)
curl -fsS -N -X POST "$SENTINEL_BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $SENTINEL_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{
    \"model\": \"$SENTINEL_MODEL\",
    \"messages\": [{\"role\": \"user\", \"content\": \"Count from 1 to 3.\"}],
    \"max_tokens\": 64,
    \"stream\": true
  }"
```

---

## 7. Application-Side Error Handling Matrix

| Status | Code | Recommended Application Action |
| --- | --- | --- |
| `400` | `capability_unsupported` / `invalid_request` | Fix request parameters (e.g., remove `temperature` for `o3-mini`, remove `response_format` for Anthropic, ensure string-only message content). Do not retry. |
| `401` | `authentication_failed` | Verify `SENTINEL_API_KEY` is valid, active, and not revoked/expired. |
| `402` | `budget_exceeded` | Surface quota/budget message cleanly to caller. **Do not retry** or silently switch models. |
| `403` | `model_not_allowed` / `authorization_failed` | Verify requested model is inside the key's `allowed_models` and key has `inference:chat` scope. |
| `422` | `pricing_unavailable` | Operator must register pricing via `POST /v1/admin/pricing` before calls can be admitted. |
| `429` | `rate_limit_exceeded` | Wait for `Retry-After` seconds before retrying. |
| `502` / `503` / `504` | Upstream auth / DB outage / timeout | Log `error.request_id`; avoid aggressive client retries on `504` (post-dispatch timeout may have already executed upstream). |
