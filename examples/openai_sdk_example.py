"""Example Python client calling LLM Sentinel Gateway via httpx (OpenAI-compatible schema).

Usage:
    SENTINEL_CLIENT_API_KEY="sgw_..." uv run python examples/openai_sdk_example.py
"""

from __future__ import annotations

import os
import sys

import httpx


def main() -> None:
    base_url = os.environ.get("SENTINEL_BASE_URL", "http://127.0.0.1:8000")
    api_key = os.environ.get("SENTINEL_CLIENT_API_KEY")
    if not api_key:
        print("Set SENTINEL_CLIENT_API_KEY=sgw_... before running.", file=sys.stderr)
        sys.exit(1)

    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": "gemini-2.5-flash",
                "messages": [
                    {"role": "system", "content": "Reply concisely."},
                    {"role": "user", "content": "Say hello from LLM Sentinel Gateway."},
                ],
                "max_tokens": 64,
                "stream": False,
            },
        )
        response.raise_for_status()
        data = response.json()
        print("Provider:", response.headers.get("X-Sentinel-Provider"))
        print("Reservation ID:", response.headers.get("X-Sentinel-Reservation-ID"))
        print("Reply:", data["choices"][0]["message"]["content"])
        print("Sentinel accounting:", data.get("sentinel"))


if __name__ == "__main__":
    main()
