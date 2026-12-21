"""Contract tests for GeminiAdapter using respx (no live API calls or spend)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from sentinel.core.exceptions import (
    CapabilityUnsupportedError,
    ErrorCategory,
    PolicyDeniedError,
    ProviderError,
    ValidationError,
)
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ProviderId
from sentinel.modules.providers.gemini import GEMINI_BASE_URL, GeminiAdapter


def _fake_cred() -> ResolvedCredential:
    return ResolvedCredential(
        provider=ProviderId.GEMINI,
        source="external_env",
        api_key="fake-test-gemini-key",
    )


def _sample_request(
    *, stream: bool = False, model: str = "gemini-2.5-flash"
) -> NormalizedChatRequest:
    return NormalizedChatRequest(
        model=model,
        messages=(
            ChatMessage(role="system", content="You are terse."),
            ChatMessage(role="user", content="Say hello."),
        ),
        max_tokens=128,
        temperature=0.2,
        stream=stream,
    )


@pytest.mark.contract
async def test_gemini_generate_success_uses_header_auth_and_normalizes_usage() -> None:
    adapter = GeminiAdapter()
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "hidden chain", "thought": True},
                                    {"text": "Hello!"},
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 14,
                        "candidatesTokenCount": 6,
                        "thoughtsTokenCount": 10,
                        "totalTokenCount": 30,
                    },
                    "modelVersion": "gemini-2.5-flash-001",
                },
            )
        )
        resp = await adapter.generate(_sample_request(), _fake_cred(), timeout_seconds=10.0)

    assert resp.provider == ProviderId.GEMINI
    assert resp.content == "Hello!"
    assert resp.finish_reason == "stop"
    assert resp.usage.is_complete is True
    assert resp.usage.prompt_tokens == 14
    # Includes thoughtsTokenCount so thinking tokens are never under-billed
    assert resp.usage.completion_tokens == 16
    assert resp.usage.total_tokens == 30

    sent = route.calls.last.request
    assert sent.headers["x-goog-api-key"] == "fake-test-gemini-key"
    assert "fake-test-gemini-key" not in str(sent.url)
    body = json.loads(sent.content)
    assert body["systemInstruction"] == {"parts": [{"text": "You are terse."}]}
    assert body["generationConfig"]["maxOutputTokens"] == 128


@pytest.mark.contract
async def test_gemini_malformed_or_missing_usage_is_never_coerced_to_zero() -> None:
    adapter = GeminiAdapter()
    assert adapter.normalize_usage({}).is_complete is False
    assert adapter.normalize_usage({"usageMetadata": {"promptTokenCount": -5}}).is_complete is False
    bad = adapter.normalize_usage(
        {"usageMetadata": {"promptTokenCount": "ten", "candidatesTokenCount": 5}}
    )
    assert bad.is_complete is False
    assert bad.prompt_tokens is None
    assert bad.completion_tokens is None


@pytest.mark.contract
async def test_gemini_ssrf_and_capability_checks_block_before_dispatch() -> None:
    with pytest.raises(PolicyDeniedError, match="allowlist"):
        GeminiAdapter(base_url="https://evil.internal.example/v1beta")

    with pytest.raises(PolicyDeniedError, match="HTTPS"):
        GeminiAdapter(base_url="http://generativelanguage.googleapis.com/v1beta")

    adapter = GeminiAdapter()

    # Path traversal in model ID rejected
    bad_model_req = _sample_request(model="../other-service")
    with pytest.raises(ValidationError):
        await adapter.generate(bad_model_req, _fake_cred(), timeout_seconds=5.0)

    # Unsupported tools capability rejected explicitly
    tool_req = NormalizedChatRequest(
        model="gemini-2.5-flash",
        messages=(ChatMessage(role="user", content="hi"),),
        max_tokens=64,
        tools=[{"type": "function", "function": {"name": "get_weather"}}],
    )
    with pytest.raises(CapabilityUnsupportedError, match="Tool calling"):
        await adapter.generate(tool_req, _fake_cred(), timeout_seconds=5.0)


@pytest.mark.contract
async def test_gemini_timeout_classification_pre_vs_post_dispatch() -> None:
    adapter = GeminiAdapter()
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ConnectTimeout("connect timed out"))
        with pytest.raises(ProviderError) as pre_exc:
            await adapter.generate(_sample_request(), _fake_cred(), timeout_seconds=5.0)
        assert pre_exc.value.category == ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH
        assert pre_exc.value.dispatch_confirmed is False
        assert pre_exc.value.retryable is True
        assert pre_exc.value.fallback_eligible is True

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ReadTimeout("read timed out"))
        with pytest.raises(ProviderError) as post_exc:
            await adapter.generate(_sample_request(), _fake_cred(), timeout_seconds=5.0)
        assert post_exc.value.category == ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH
        assert post_exc.value.dispatch_confirmed is True
        assert post_exc.value.retryable is False
        assert post_exc.value.fallback_eligible is False


@pytest.mark.contract
async def test_gemini_http_error_normalization_auth_vs_rate_limit() -> None:
    adapter = GeminiAdapter()
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(return_value=httpx.Response(401, json={"error": "bad key"}))
        with pytest.raises(ProviderError) as auth_exc:
            await adapter.generate(_sample_request(), _fake_cred(), timeout_seconds=5.0)
        assert auth_exc.value.category == ErrorCategory.PROVIDER_AUTH
        assert auth_exc.value.retryable is False
        assert auth_exc.value.fallback_eligible is False
        assert auth_exc.value.dispatch_confirmed is False

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(
            return_value=httpx.Response(429, json={"error": "rate limited"})
        )
        with pytest.raises(ProviderError) as rl_exc:
            await adapter.generate(_sample_request(), _fake_cred(), timeout_seconds=5.0)
        assert rl_exc.value.category == ErrorCategory.PROVIDER_RATE_LIMIT
        assert rl_exc.value.retryable is True
        assert rl_exc.value.fallback_eligible is True
        assert rl_exc.value.dispatch_confirmed is False


@pytest.mark.contract
async def test_gemini_sse_stream_yields_deltas_and_final_usage() -> None:
    adapter = GeminiAdapter()
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:streamGenerateContent?alt=sse"

    sse_body = (
        'data: {"candidates":[{"content":{"parts":[{"text":"Hel"}]}}]}\n\n'
        'data: {"candidates":[{"content":{"parts":[{"text":"lo!"}]},"finishReason":"STOP"}],'
        '"usageMetadata":{"promptTokenCount":8,"candidatesTokenCount":3,"totalTokenCount":11}}\n\n'
    )
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_body.encode("utf-8"),
            )
        )
        chunks = [
            chunk
            async for chunk in adapter.stream(
                _sample_request(stream=True), _fake_cred(), timeout_seconds=10.0
            )
        ]

    text_deltas = "".join(c.delta_content for c in chunks)
    assert text_deltas == "Hello!"
    assert chunks[-1].is_final is True
    assert chunks[-1].finish_reason == "stop"
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.prompt_tokens == 8
    assert chunks[-1].usage.completion_tokens == 3
