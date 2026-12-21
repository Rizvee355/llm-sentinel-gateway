"""Manually enabled live provider smoke tests.

Disabled by default (never run in CI or automated suites without explicit maintainer opt-in).
To run manually with your own provider credentials:
    SENTINEL_RUN_LIVE_TESTS=1 GEMINI_API_KEY=... uv run pytest -m live -v
"""

from __future__ import annotations

import os

import pytest

from sentinel.config import Settings
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ProviderId
from sentinel.modules.credentials import ExternalCredentialResolver
from sentinel.modules.providers.gemini import GeminiAdapter

LIVE_ENABLED = os.environ.get("SENTINEL_RUN_LIVE_TESTS") == "1"


@pytest.mark.live
@pytest.mark.skipif(
    not (LIVE_ENABLED and os.environ.get("GEMINI_API_KEY")),
    reason="Live Gemini test requires SENTINEL_RUN_LIVE_TESTS=1 and GEMINI_API_KEY",
)
async def test_live_gemini_smoke() -> None:
    resolver = ExternalCredentialResolver(Settings(env="test"))
    cred = resolver.resolve(ProviderId.GEMINI)
    adapter = GeminiAdapter()
    req = NormalizedChatRequest(
        model="gemini-2.5-flash",
        messages=(ChatMessage(role="user", content="Reply with one word: pong"),),
        max_tokens=16,
    )
    resp = await adapter.generate(req, cred, timeout_seconds=20.0)
    assert resp.content.strip()
    assert resp.usage.is_complete is True
