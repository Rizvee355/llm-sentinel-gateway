"""Contract tests for OpenAIAdapter using respx (no live API calls or spend)."""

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
)
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ProviderId
from sentinel.modules.providers.openai import OPENAI_BASE_URL, OpenAIAdapter


def _fake_cred() -> ResolvedCredential:
    return ResolvedCredential(
        provider=ProviderId.OPENAI.value,
        source="external_env",
        api_key="sk-proj-fake-openai-test-key-0000000000",
    )


def _sample_req(
    *,
    model: str = "gpt-4o-mini",
    stream: bool = False,
    temperature: float | None = 0.2,
    response_format: dict[str, str] | None = None,
) -> NormalizedChatRequest:
    return NormalizedChatRequest(
        model=model,
        messages=(
            ChatMessage(role="system", content="You are concise."),
            ChatMessage(role="user", content="Ping"),
        ),
        max_tokens=128,
        temperature=temperature,
        stream=stream,
        response_format=response_format,
    )


@pytest.mark.contract
async def test_openai_generate_auth_headers_request_and_usage_normalization() -> None:
    adapter = OpenAIAdapter(organization="org-test-123", project="proj-test-456")
    endpoint = f"{OPENAI_BASE_URL}/chat/completions"

    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "chatcmpl-openai-abc",
                    "model": "gpt-4o-mini-2024-07-18",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": '{"ok": true}'},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 50,
                        "completion_tokens": 12,
                        "total_tokens": 62,
                        "prompt_tokens_details": {"cached_tokens": 20},
                        "completion_tokens_details": {"reasoning_tokens": 4},
                    },
                },
            )
        )
        resp = await adapter.generate(
            _sample_req(response_format={"type": "json_object"}),
            _fake_cred(),
            timeout_seconds=10.0,
        )

    assert resp.provider == ProviderId.OPENAI.value
    assert resp.content == '{"ok": true}'
    assert resp.finish_reason == "stop"
    assert resp.usage.is_complete is True
    assert resp.usage.prompt_tokens == 50
    assert resp.usage.completion_tokens == 12
    assert resp.usage.cache_read_input_tokens == 20
    assert resp.usage.reasoning_tokens == 4

    sent = route.calls.last.request
    assert sent.headers["Authorization"] == "Bearer sk-proj-fake-openai-test-key-0000000000"
    assert sent.headers["OpenAI-Organization"] == "org-test-123"
    assert sent.headers["OpenAI-Project"] == "proj-test-456"
    body = json.loads(sent.content)
    assert body["model"] == "gpt-4o-mini"
    assert body["max_completion_tokens"] == 128
    assert body["response_format"] == {"type": "json_object"}


@pytest.mark.contract
async def test_openai_reasoning_model_rejects_unsupported_sampling_params() -> None:
    adapter = OpenAIAdapter()

    # o3-mini does NOT support custom temperature; must fail explicitly (never silently drop)
    with pytest.raises(CapabilityUnsupportedError, match="temperature"):
        await adapter.generate(
            _sample_req(model="o3-mini", temperature=0.7),
            _fake_cred(),
            timeout_seconds=10.0,
        )

    # o3-mini without temperature succeeds cleanly
    endpoint = f"{OPENAI_BASE_URL}/chat/completions"
    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "chatcmpl-o3",
                    "model": "o3-mini",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "reasoned answer"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 40, "total_tokens": 55},
                },
            )
        )
        resp = await adapter.generate(
            _sample_req(model="o3-mini", temperature=None),
            _fake_cred(),
            timeout_seconds=10.0,
        )
    assert resp.content == "reasoned answer"
    body = json.loads(route.calls.last.request.content)
    assert "temperature" not in body
    assert body["max_completion_tokens"] == 128


@pytest.mark.contract
async def test_openai_sse_streaming_sends_include_usage_and_parses_final_chunk() -> None:
    adapter = OpenAIAdapter()
    endpoint = f"{OPENAI_BASE_URL}/chat/completions"
    sse_data = (
        'data: {"id":"chatcmpl-s1","choices":[{"delta":{"role":"assistant","content":"Hel"}}]}\n\n'
        'data: {"id":"chatcmpl-s1","choices":'
        '[{"delta":{"content":"lo!"},"finish_reason":"stop"}]}\n\n'
        'data: {"id":"chatcmpl-s1","choices":[],"usage":'
        '{"prompt_tokens":18,"completion_tokens":5,"total_tokens":23}}\n\n'
        "data: [DONE]\n\n"
    )
    with respx.mock(assert_all_called=True) as mock_router:
        route = mock_router.post(endpoint).mock(
            return_value=httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=sse_data.encode("utf-8"),
            )
        )
        chunks = [
            c
            async for c in adapter.stream(
                _sample_req(stream=True), _fake_cred(), timeout_seconds=10.0
            )
        ]

    body = json.loads(route.calls.last.request.content)
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert "".join(c.delta_content for c in chunks) == "Hello!"
    assert chunks[-1].is_final is True
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.prompt_tokens == 18
    assert chunks[-1].usage.completion_tokens == 5


@pytest.mark.contract
async def test_openai_model_discovery_errors_timeouts_and_ssrf() -> None:
    with pytest.raises(PolicyDeniedError, match="allowlist"):
        OpenAIAdapter(base_url="https://evil.internal.example/v1")

    adapter = OpenAIAdapter()
    models_url = f"{OPENAI_BASE_URL}/models"
    with respx.mock(assert_all_called=True) as mock_router:
        mock_router.get(models_url).mock(
            return_value=httpx.Response(
                200,
                json={"object": "list", "data": [{"id": "gpt-4o"}, {"id": "gpt-4.1-mini"}]},
            )
        )
        discovered = await adapter.discover_models(_fake_cred(), timeout_seconds=5.0)
    assert discovered == ["gpt-4.1-mini", "gpt-4o"]

    endpoint = f"{OPENAI_BASE_URL}/chat/completions"
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(return_value=httpx.Response(401, json={"error": "bad key"}))
        with pytest.raises(ProviderError) as auth_exc:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert auth_exc.value.category == ErrorCategory.PROVIDER_AUTH
        assert auth_exc.value.fallback_eligible is False

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ConnectTimeout("connect timeout"))
        with pytest.raises(ProviderError) as pre_exc:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert pre_exc.value.dispatch_confirmed is False
        assert pre_exc.value.retryable is True

    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(side_effect=httpx.ReadTimeout("read timeout"))
        with pytest.raises(ProviderError) as post_exc:
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
        assert post_exc.value.dispatch_confirmed is True
        assert post_exc.value.fallback_eligible is False

    # Redirect must be blocked explicitly
    with respx.mock() as mock_router:
        mock_router.post(endpoint).mock(
            return_value=httpx.Response(302, headers={"Location": "http://169.254.169.254/"})
        )
        with pytest.raises(PolicyDeniedError, match="redirect"):
            await adapter.generate(_sample_req(), _fake_cred(), timeout_seconds=5.0)
