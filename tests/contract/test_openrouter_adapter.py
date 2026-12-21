"""Contract tests for OpenRouterAdapter using respx (no live API calls or spend)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from sentinel.core.exceptions import (
    ErrorCategory,
    PolicyDeniedError,
    ProviderError,
    ValidationError,
)
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ProviderId
from sentinel.modules.providers.openrouter import OPENROUTER_BASE_URL, OpenRouterAdapter


def _fake_cred() -> ResolvedCredential:
    return ResolvedCredential(
        provider=ProviderId.OPENROUTER,
        source="external_env",
        api_key="sk-or-v1-fake-test-key-000000000000",
    )


def _sample_req(*, stream: bool = False) -> NormalizedChatRequest:
    return NormalizedChatRequest(
        model="openai/gpt-4o-mini",
        messages=(
            ChatMessage(role="system", content="Be concise."),
            ChatMessage(role="user", content="Ping"),
        ),
        max_tokens=128,
        stream=stream,
        provider_extensions={"openrouter": {"provider": {"allow_fallbacks": False}}},
    )


@pytest.mark.contract
async def test_openrouter_generate_preserves_slug_routing_extensions_and_usage() -> None:
    adapter = OpenRouterAdapter(site_url="https://example.org", app_name="sentinel-test")
    endpoint = f"{OPENROUTER_BASE_URL}/chat/completions"

    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "gen-openrouter-123",
                    "model": "openai/gpt-4o-mini",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "Pong!"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 20,
                        "completion_tokens": 4,
                        "total_tokens": 24,
                        "cost": 0.00001,
                    },
                },
            )
        )
        resp = await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=10.0)

    assert resp.provider == ProviderId.OPENROUTER
    assert resp.model == "openai/gpt-4o-mini"
    assert resp.content == "Pong!"
    assert resp.usage.is_complete is True
    assert resp.usage.prompt_tokens == 20
    assert resp.usage.completion_tokens == 4

    sent = route.calls.last.request
    assert sent.headers["Authorization"] == "Bearer sk-or-v1-fake-test-key-000000000000"
    assert sent.headers["HTTP-Referer"] == "https://example.org"
    assert sent.headers["X-Title"] == "sentinel-test"
    body = json.loads(sent.content)
    assert body["model"] == "openai/gpt-4o-mini"
    assert body["provider"] == {"allow_fallbacks": False}


@pytest.mark.contract
async def test_openrouter_ssrf_slug_validation_and_timeout_classification() -> None:
    with pytest.raises(PolicyDeniedError, match="allowlist"):
        OpenRouterAdapter(base_url="https://attacker.example/api/v1")

    adapter = OpenRouterAdapter()
    bad_req = NormalizedChatRequest(
        model="missing-provider-prefix",
        messages=(ChatMessage(role="user", content="hi"),),
        max_tokens=32,
    )
    with pytest.raises(ValidationError):
        await adapter.generate(bad_req, _fake_cred(), timeout_seconds=5.0)

    endpoint = f"{OPENROUTER_BASE_URL}/chat/completions"
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ConnectTimeout("connect failed"))
        with pytest.raises(ProviderError) as pre:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert pre.value.category == ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH
        assert pre.value.dispatch_confirmed is False

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ReadTimeout("read timed out"))
        with pytest.raises(ProviderError) as post:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert post.value.category == ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH
        assert post.value.dispatch_confirmed is True
        assert post.value.fallback_eligible is False


@pytest.mark.contract
async def test_openrouter_sse_streaming_handles_keepalive_usage_and_midstream_errors() -> None:
    adapter = OpenRouterAdapter()
    endpoint = f"{OPENROUTER_BASE_URL}/chat/completions"

    sse_ok = (
        ": OPENROUTER PROCESSING\n\n"
        'data: {"id":"gen-1","choices":[{"delta":{"content":"Hi "}}]}\n\n'
        'data: {"id":"gen-1","choices":[{"delta":{"content":"there"},"finish_reason":"stop"}]}\n\n'
        'data: {"id":"gen-1","choices":[],"usage":'
        '{"prompt_tokens":12,"completion_tokens":5,"total_tokens":17}}\n\n'
        "data: [DONE]\n\n"
    )
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_ok.encode("utf-8"),
            )
        )
        chunks = [
            c
            async for c in adapter.stream(
                _sample_req(stream=True), _fake_cred(), timeout_seconds=10.0
            )
        ]

    assert "".join(c.delta_content for c in chunks) == "Hi there"
    assert chunks[-1].is_final is True
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.prompt_tokens == 12
    assert chunks[-1].usage.completion_tokens == 5

    # Mid-stream error object must raise ProviderError with dispatch_confirmed=True
    sse_err = (
        'data: {"id":"gen-2","choices":[{"delta":{"content":"partial"}}]}\n\n'
        'data: {"error":{"code":502,"message":"upstream failed mid-stream"}}\n\n'
    )
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_err.encode("utf-8"),
            )
        )
        with pytest.raises(ProviderError) as mid_err:
            _ = [
                c
                async for c in adapter.stream(
                    _sample_req(stream=True), _fake_cred(), timeout_seconds=10.0
                )
            ]
        assert mid_err.value.dispatch_confirmed is True
