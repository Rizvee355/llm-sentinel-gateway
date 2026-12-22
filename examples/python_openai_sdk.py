"""Official OpenAI Python SDK integration example for LLM Sentinel Gateway.

Demonstrates:
  - Routing through Sentinel's OpenAI-compatible /v1/chat/completions endpoint
  - Model listing, standard completion, SSE streaming, and error handling
  - Zero hardcoded secrets (configured strictly via environment variables)

Usage:
  SENTINEL_BASE_URL="http://127.0.0.1:8000/v1" \
  SENTINEL_API_KEY="sgw_..." \
  SENTINEL_MODEL="openai:gpt-4.1-mini" \
  uv run --with openai python examples/python_openai_sdk.py
"""

from __future__ import annotations

import os
import sys

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI


def main() -> int:
    base_url = os.environ.get("SENTINEL_BASE_URL", "http://127.0.0.1:8000/v1")
    api_key = os.environ.get("SENTINEL_API_KEY", "").strip()
    model = os.environ.get("SENTINEL_MODEL", "openai:gpt-4.1-mini")

    if not api_key:
        print("Error: set SENTINEL_API_KEY=sgw_... before running.", file=sys.stderr)
        return 1

    # max_retries=0 lets Sentinel's deterministic routing/retry engine own retries.
    client = OpenAI(base_url=base_url, api_key=api_key, timeout=30.0, max_retries=0)

    try:
        # 1. List permitted models
        models = client.models.list()
        print("Available models:", [m.id for m in models.data])

        # 2. Normal (non-streaming) chat completion
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "Reply concisely."},
                {"role": "user", "content": "Say hello from LLM Sentinel Gateway."},
            ],
            max_tokens=64,
        )
        print("Normal reply:", completion.choices[0].message.content)
        print("Usage:", completion.usage)

        # 3. Streaming chat completion (SSE)
        print("Streaming reply: ", end="", flush=True)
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
        return 0
    except APIStatusError as exc:
        print(f"Gateway returned HTTP {exc.status_code}: {exc.body}", file=sys.stderr)
        if exc.status_code == 402:
            print("Budget exceeded — do not retry automatically.", file=sys.stderr)
        elif exc.status_code == 422:
            print("Pricing unavailable — register pricing via /v1/admin/pricing.", file=sys.stderr)
        elif exc.status_code == 429:
            retry_after = exc.response.headers.get("Retry-After", "unknown")
            print(f"Rate limited — retry after {retry_after}s.", file=sys.stderr)
        return 2
    except (APITimeoutError, APIConnectionError) as exc:
        print(f"Gateway transport error: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
