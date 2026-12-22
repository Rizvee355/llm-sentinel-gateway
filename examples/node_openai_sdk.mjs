/**
 * Official OpenAI Node.js SDK integration example for LLM Sentinel Gateway.
 *
 * Demonstrates:
 *   - Routing through Sentinel's OpenAI-compatible /v1/chat/completions endpoint
 *   - Model listing, standard completion, SSE streaming, and error handling
 *   - Zero hardcoded secrets (configured strictly via environment variables)
 *
 * Usage:
 *   npm install openai
 *   SENTINEL_BASE_URL="http://127.0.0.1:8000/v1" \
 *   SENTINEL_API_KEY="sgw_..." \
 *   SENTINEL_MODEL="openai:gpt-4.1-mini" \
 *   node examples/node_openai_sdk.mjs
 */

import OpenAI from "openai";

const baseURL = process.env.SENTINEL_BASE_URL ?? "http://127.0.0.1:8000/v1";
const apiKey = (process.env.SENTINEL_API_KEY ?? "").trim();
const model = process.env.SENTINEL_MODEL ?? "openai:gpt-4.1-mini";

if (!apiKey) {
  console.error("Error: set SENTINEL_API_KEY=sgw_... before running.");
  process.exit(1);
}

// maxRetries: 0 lets Sentinel's deterministic routing/retry engine own retries.
const client = new OpenAI({
  baseURL,
  apiKey,
  timeout: 30_000,
  maxRetries: 0,
});

async function main() {
  // 1. List permitted models
  const models = await client.models.list();
  console.log(
    "Available models:",
    models.data.map((m) => m.id)
  );

  // 2. Normal (non-streaming) chat completion
  const completion = await client.chat.completions.create({
    model,
    messages: [
      { role: "system", content: "Reply concisely." },
      { role: "user", content: "Say hello from LLM Sentinel Gateway." },
    ],
    max_tokens: 64,
  });
  console.log("Normal reply:", completion.choices[0]?.message?.content);
  console.log("Usage:", completion.usage);

  // 3. Streaming chat completion (SSE)
  process.stdout.write("Streaming reply: ");
  const stream = await client.chat.completions.create({
    model,
    messages: [{ role: "user", content: "Count from 1 to 3." }],
    max_tokens: 64,
    stream: true,
  });
  for await (const chunk of stream) {
    const delta = chunk.choices[0]?.delta?.content;
    if (delta) {
      process.stdout.write(delta);
    }
  }
  process.stdout.write("\n");
}

main().catch((err) => {
  if (err instanceof OpenAI.APIError) {
    console.error(`Gateway returned HTTP ${err.status}:`, err.error ?? err.message);
    if (err.status === 402) {
      console.error("Budget exceeded — do not retry automatically.");
    } else if (err.status === 422) {
      console.error("Pricing unavailable — register pricing via /v1/admin/pricing.");
    } else if (err.status === 429) {
      const retryAfter = err.headers?.["retry-after"] ?? "unknown";
      console.error(`Rate limited — retry after ${retryAfter}s.`);
    }
    process.exit(2);
  }
  console.error("Gateway transport error:", err);
  process.exit(3);
});
