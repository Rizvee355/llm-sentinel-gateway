"""Manually enabled live provider smoke tests for all five built-in providers.

Disabled by default (never run in CI or automated suites without explicit maintainer opt-in).
To run manually with your own provider credentials:
    SENTINEL_RUN_LIVE_TESTS=1 GEMINI_API_KEY=... uv run pytest -m live -k gemini -v
    SENTINEL_RUN_LIVE_TESTS=1 OPENAI_API_KEY=... uv run pytest -m live -k openai -v
    SENTINEL_RUN_LIVE_TESTS=1 ANTHROPIC_API_KEY=... uv run pytest -m live -k anthropic -v
"""

from __future__ import annotations

import os

import pytest

from sentinel.config import Settings
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ProviderId
from sentinel.modules.credentials import ExternalCredentialResolver
from sentinel.modules.providers import (
    AnthropicAdapter,
    BedrockAdapter,
    GeminiAdapter,
    OpenAIAdapter,
    OpenRouterAdapter,
)

LIVE_ENABLED = os.environ.get("SENTINEL_RUN_LIVE_TESTS") == "1"


@pytest.mark.live
@pytest.mark.skipif(
    not (LIVE_ENABLED and os.environ.get("GEMINI_API_KEY")),
    reason="Live Gemini test requires SENTINEL_RUN_LIVE_TESTS=1 and GEMINI_API_KEY",
)
async def test_live_gemini_smoke() -> None:
    resolver = ExternalCredentialResolver(Settings(env="test"))
    cred = resolver.resolve(ProviderId.GEMINI.value)
    adapter = GeminiAdapter()
    req = NormalizedChatRequest(
        model="gemini-2.5-flash",
        messages=(ChatMessage(role="user", content="Reply with one word: pong"),),
        max_tokens=16,
    )
    resp = await adapter.generate(req, cred, timeout_seconds=20.0)
    assert resp.content.strip()
    assert resp.usage.is_complete is True


@pytest.mark.live
@pytest.mark.skipif(
    not (LIVE_ENABLED and os.environ.get("OPENROUTER_API_KEY")),
    reason="Live OpenRouter test requires SENTINEL_RUN_LIVE_TESTS=1 and OPENROUTER_API_KEY",
)
async def test_live_openrouter_smoke() -> None:
    resolver = ExternalCredentialResolver(Settings(env="test"))
    cred = resolver.resolve(ProviderId.OPENROUTER.value)
    adapter = OpenRouterAdapter()
    req = NormalizedChatRequest(
        model="openai/gpt-4o-mini",
        messages=(ChatMessage(role="user", content="Reply with one word: pong"),),
        max_tokens=16,
    )
    resp = await adapter.generate(req, cred, timeout_seconds=20.0)
    assert resp.content.strip()
    assert resp.usage.is_complete is True


@pytest.mark.live
@pytest.mark.skipif(
    not (LIVE_ENABLED and os.environ.get("SENTINEL_LIVE_BEDROCK") == "1"),
    reason=(
        "Live Bedrock test requires SENTINEL_RUN_LIVE_TESTS=1 and "
        "SENTINEL_LIVE_BEDROCK=1 with AWS IAM credentials"
    ),
)
async def test_live_bedrock_smoke() -> None:
    resolver = ExternalCredentialResolver(Settings(env="test"))
    cred = resolver.resolve(ProviderId.BEDROCK.value)
    adapter = BedrockAdapter(default_region=cred.aws_region or "us-east-1")
    req = NormalizedChatRequest(
        model="amazon.nova-lite-v1:0",
        messages=(ChatMessage(role="user", content="Reply with one word: pong"),),
        max_tokens=16,
    )
    resp = await adapter.generate(req, cred, timeout_seconds=20.0)
    assert resp.content.strip()
    assert resp.usage.is_complete is True


@pytest.mark.live
@pytest.mark.skipif(
    not (LIVE_ENABLED and os.environ.get("OPENAI_API_KEY")),
    reason="Live OpenAI test requires SENTINEL_RUN_LIVE_TESTS=1 and OPENAI_API_KEY",
)
async def test_live_openai_smoke() -> None:
    resolver = ExternalCredentialResolver(Settings(env="test"))
    cred = resolver.resolve(ProviderId.OPENAI.value)
    adapter = OpenAIAdapter()
    req = NormalizedChatRequest(
        model="gpt-4o-mini",
        messages=(ChatMessage(role="user", content="Reply with one word: pong"),),
        max_tokens=16,
    )
    resp = await adapter.generate(req, cred, timeout_seconds=20.0)
    assert resp.content.strip()
    assert resp.usage.is_complete is True


@pytest.mark.live
@pytest.mark.skipif(
    not (LIVE_ENABLED and os.environ.get("ANTHROPIC_API_KEY")),
    reason="Live Anthropic test requires SENTINEL_RUN_LIVE_TESTS=1 and ANTHROPIC_API_KEY",
)
async def test_live_anthropic_smoke() -> None:
    resolver = ExternalCredentialResolver(Settings(env="test"))
    cred = resolver.resolve(ProviderId.ANTHROPIC.value)
    adapter = AnthropicAdapter()
    req = NormalizedChatRequest(
        model="claude-3-5-haiku-20241022",
        messages=(ChatMessage(role="user", content="Reply with one word: pong"),),
        max_tokens=16,
    )
    resp = await adapter.generate(req, cred, timeout_seconds=20.0)
    assert resp.content.strip()
    assert resp.usage.is_complete is True
