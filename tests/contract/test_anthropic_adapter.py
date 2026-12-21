"""Contract tests for AnthropicAdapter (Messages API) using respx (no live calls)."""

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
from sentinel.modules.providers.anthropic import ANTHROPIC_BASE_URL, AnthropicAdapter


def _fake_cred() -> ResolvedCredential:
    return ResolvedCredential(
        provider=ProviderId.ANTHROPIC.value,
        source="external_env",
        api_key="sk-ant-api03-fake-test-key-00000000000000",
    )


def _sample_req(*, stream: bool = False) -> NormalizedChatRequest:
    return NormalizedChatRequest(
        model="claude-sonnet-4-20250514",
        messages=(
            ChatMessage(role="system", content="You are an expert backend architect."),
            ChatMessage(role="user", content="Explain atomic reservations."),
        ),
        max_tokens=256,
        temperature=0.3,
        stop=("END",),
        stream=stream,
        provider_extensions={
            "anthropic": {
                "beta": "prompt-caching-2024-07-31",
                "system_cache_control": {"type": "ephemeral"},
            }
        },
    )


@pytest.mark.contract
async def test_anthropic_generate_headers_translation_content_blocks_and_cache_usage() -> None:
    adapter = AnthropicAdapter(api_version="2023-06-01")
    endpoint = f"{ANTHROPIC_BASE_URL}/messages"

    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "msg_01AbCdEf",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-sonnet-4-20250514",
                    "content": [
                        {"type": "thinking", "thinking": "internal thought"},
                        {
                            "type": "text",
                            "text": "Atomic reservations lock budget before dispatch.",
                        },
                    ],
                    "stop_reason": "end_turn",
                    "usage": {
                        "input_tokens": 100,
                        "cache_creation_input_tokens": 200,
                        "cache_read_input_tokens": 50,
                        "output_tokens": 25,
                    },
                },
            )
        )
        resp = await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=10.0)

    assert resp.provider == ProviderId.ANTHROPIC.value
    assert resp.content == "Atomic reservations lock budget before dispatch."
    assert resp.finish_reason == "stop"
    assert resp.usage.is_complete is True
    # Conservative prompt_tokens includes input + cache_creation + cache_read (100+200+50=350)
    assert resp.usage.prompt_tokens == 350
    assert resp.usage.completion_tokens == 25
    assert resp.usage.cache_creation_input_tokens == 200
    assert resp.usage.cache_read_input_tokens == 50
    assert resp.usage.total_tokens == 375

    sent = route.calls.last.request
    assert sent.headers["x-api-key"] == "sk-ant-api03-fake-test-key-00000000000000"
    assert "Authorization" not in sent.headers
    assert sent.headers["anthropic-version"] == "2023-06-01"
    assert sent.headers["anthropic-beta"] == "prompt-caching-2024-07-31"

    body = json.loads(sent.content)
    assert body["system"] == [
        {
            "type": "text",
            "text": "You are an expert backend architect.",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "Explain atomic reservations."}]}
    ]
    assert body["stop_sequences"] == ["END"]
    assert body["max_tokens"] == 256


@pytest.mark.contract
async def test_anthropic_sse_streaming_merges_start_and_delta_usage_and_errors() -> None:
    adapter = AnthropicAdapter()
    endpoint = f"{ANTHROPIC_BASE_URL}/messages"

    sse_payload = (
        "event: message_start\n"
        'data: {"type":"message_start","message":{"id":"msg_stream_1","usage":'
        '{"input_tokens":40,"cache_creation_input_tokens":10,"cache_read_input_tokens":5,'
        '"output_tokens":1}}}\n\n'
        "event: ping\n"
        'data: {"type":"ping"}\n\n'
        "event: content_block_delta\n"
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"text_delta","text":"Claude "}}\n\n'
        "event: content_block_delta\n"
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"text_delta","text":"streams!"}}\n\n'
        "event: message_delta\n"
        'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
        '"usage":{"output_tokens":14}}\n\n'
        "event: message_stop\n"
        'data: {"type":"message_stop"}\n\n'
    )
    with respx.mock(assert_all_called=True) as mock_router:
        mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_payload.encode("utf-8"),
            )
        )
        chunks = [
            c
            async for c in adapter.stream(
                _sample_req(stream=True), _fake_cred(), timeout_seconds=10.0
            )
        ]

    assert "".join(c.delta_content for c in chunks) == "Claude streams!"
    final = chunks[-1]
    assert final.is_final is True
    assert final.finish_reason == "stop"
    assert final.usage is not None
    assert final.usage.prompt_tokens == 55  # 40 + 10 + 5
    assert final.usage.completion_tokens == 14
    assert final.usage.cache_creation_input_tokens == 10
    assert final.usage.cache_read_input_tokens == 5

    # Mid-stream Anthropic error event -> dispatch_confirmed=True
    sse_err = (
        "event: error\n"
        'data: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}\n\n'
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


@pytest.mark.contract
async def test_anthropic_translation_guards_errors_timeouts_and_ssrf() -> None:
    with pytest.raises(PolicyDeniedError, match="allowlist"):
        AnthropicAdapter(base_url="https://attacker.example/v1")

    with pytest.raises(ValidationError, match="version"):
        AnthropicAdapter(api_version="bad-version")

    adapter = AnthropicAdapter()

    # OpenAI response_format must fail explicitly (never silently discarded)
    with pytest.raises(CapabilityUnsupportedError, match="response_format"):
        await adapter.generate(
            NormalizedChatRequest(
                model="claude-sonnet-4-20250514",
                messages=(ChatMessage(role="user", content="hi"),),
                max_tokens=64,
                response_format={"type": "json_object"},
            ),
            _fake_cred(),
            timeout_seconds=5.0,
        )

    # Simultaneous temperature + top_p rejected explicitly
    with pytest.raises(ValidationError, match="temperature and top_p"):
        await adapter.generate(
            NormalizedChatRequest(
                model="claude-sonnet-4-20250514",
                messages=(ChatMessage(role="user", content="hi"),),
                max_tokens=64,
                temperature=0.5,
                top_p=0.9,
            ),
            _fake_cred(),
            timeout_seconds=5.0,
        )

    # First non-system message must be 'user'
    with pytest.raises(ValidationError, match="role 'user'"):
        await adapter.generate(
            NormalizedChatRequest(
                model="claude-sonnet-4-20250514",
                messages=(ChatMessage(role="assistant", content="hello first"),),
                max_tokens=64,
            ),
            _fake_cred(),
            timeout_seconds=5.0,
        )

    endpoint = f"{ANTHROPIC_BASE_URL}/messages"
    # HTTP 529 overloaded_error -> retryable & fallback eligible, pre-dispatch
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(return_value=httpx.Response(529, json={"type": "error"}))
        with pytest.raises(ProviderError) as ov:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert ov.value.category == ErrorCategory.PROVIDER_UNAVAILABLE
        assert ov.value.retryable is True
        assert ov.value.fallback_eligible is True
        assert ov.value.dispatch_confirmed is False

    # HTTP 401 -> no fallback
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(return_value=httpx.Response(401, json={"type": "error"}))
        with pytest.raises(ProviderError) as auth:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert auth.value.category == ErrorCategory.PROVIDER_AUTH
        assert auth.value.fallback_eligible is False

    # ConnectTimeout vs ReadTimeout
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ConnectTimeout("connect failed"))
        with pytest.raises(ProviderError) as pre:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert pre.value.dispatch_confirmed is False

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ReadTimeout("read hung"))
        with pytest.raises(ProviderError) as post:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert post.value.dispatch_confirmed is True
        assert post.value.fallback_eligible is False
