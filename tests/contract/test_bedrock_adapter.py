"""Contract tests for AWS BedrockAdapter using controlled client doubles (no live AWS calls)."""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    NoCredentialsError,
    ReadTimeoutError,
)

from sentinel.core.exceptions import (
    CapabilityUnsupportedError,
    ErrorCategory,
    PolicyDeniedError,
    ProviderError,
)
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ProviderId
from sentinel.modules.providers.bedrock import BedrockAdapter


class _FakeBedrockRuntimeClient:
    def __init__(
        self,
        *,
        converse_response: dict[str, Any] | None = None,
        stream_events: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._converse_response = converse_response
        self._stream_events = stream_events
        self._error = error
        self.last_kwargs: dict[str, Any] | None = None

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        self.last_kwargs = kwargs
        if self._error is not None:
            raise self._error
        assert self._converse_response is not None
        return self._converse_response

    def converse_stream(self, **kwargs: Any) -> dict[str, Any]:
        self.last_kwargs = kwargs
        if self._error is not None:
            raise self._error
        return {"stream": iter(self._stream_events or [])}


def _iam_cred() -> ResolvedCredential:
    return ResolvedCredential(
        provider=ProviderId.BEDROCK,
        source="aws_default_chain",
        aws_region="us-east-1",
        use_default_aws_chain=True,
    )


def _sample_req(*, stream: bool = False) -> NormalizedChatRequest:
    return NormalizedChatRequest(
        model="amazon.nova-lite-v1:0",
        messages=(
            ChatMessage(role="system", content="You are helpful."),
            ChatMessage(role="user", content="Hello Bedrock"),
        ),
        max_tokens=256,
        temperature=0.3,
        stream=stream,
    )


@pytest.mark.contract
async def test_bedrock_converse_success_and_usage_normalization() -> None:
    fake_client = _FakeBedrockRuntimeClient(
        converse_response={
            "output": {"message": {"role": "assistant", "content": [{"text": "Hello from Nova!"}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 18, "outputTokens": 7, "totalTokens": 25},
            "metrics": {"latencyMs": 140},
        }
    )
    adapter = BedrockAdapter(client_factory=lambda _c, _t: fake_client)
    resp = await adapter.generate(_sample_req(), _iam_cred(), timeout_seconds=15.0)

    assert resp.provider == ProviderId.BEDROCK
    assert resp.content == "Hello from Nova!"
    assert resp.finish_reason == "stop"
    assert resp.usage.is_complete is True
    assert resp.usage.prompt_tokens == 18
    assert resp.usage.completion_tokens == 7
    assert fake_client.last_kwargs is not None
    assert fake_client.last_kwargs["modelId"] == "amazon.nova-lite-v1:0"
    assert fake_client.last_kwargs["system"] == [{"text": "You are helpful."}]
    assert fake_client.last_kwargs["inferenceConfig"]["maxTokens"] == 256


@pytest.mark.contract
async def test_bedrock_converse_stream_yields_deltas_and_metadata_usage() -> None:
    fake_client = _FakeBedrockRuntimeClient(
        stream_events=[
            {"contentBlockDelta": {"delta": {"text": "Chunk 1 "}}},
            {"contentBlockDelta": {"delta": {"text": "Chunk 2"}}},
            {"messageStop": {"stopReason": "end_turn"}},
            {"metadata": {"usage": {"inputTokens": 15, "outputTokens": 6, "totalTokens": 21}}},
        ]
    )
    adapter = BedrockAdapter(client_factory=lambda _c, _t: fake_client)
    chunks = [
        c async for c in adapter.stream(_sample_req(stream=True), _iam_cred(), timeout_seconds=15.0)
    ]

    assert "".join(c.delta_content for c in chunks) == "Chunk 1 Chunk 2"
    assert chunks[-1].is_final is True
    assert chunks[-1].finish_reason == "stop"
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.prompt_tokens == 15
    assert chunks[-1].usage.completion_tokens == 6


@pytest.mark.contract
async def test_bedrock_error_timeout_region_and_capability_classification() -> None:
    with pytest.raises(PolicyDeniedError, match="region"):
        BedrockAdapter(default_region="http://169.254.169.254")

    # Missing IAM credentials
    no_cred_adapter = BedrockAdapter(
        client_factory=lambda _c, _t: _FakeBedrockRuntimeClient(error=NoCredentialsError())
    )
    with pytest.raises(ProviderError) as nc:
        await no_cred_adapter.generate(_sample_req(), _iam_cred(), timeout_seconds=10.0)
    assert nc.value.category == ErrorCategory.PROVIDER_AUTH
    assert nc.value.fallback_eligible is False
    assert nc.value.dispatch_confirmed is False

    # AccessDeniedException -> PROVIDER_AUTH, no fallback
    access_denied = ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
        "Converse",
    )
    denied_adapter = BedrockAdapter(
        client_factory=lambda _c, _t: _FakeBedrockRuntimeClient(error=access_denied)
    )
    with pytest.raises(ProviderError) as ad:
        await denied_adapter.generate(_sample_req(), _iam_cred(), timeout_seconds=10.0)
    assert ad.value.category == ErrorCategory.PROVIDER_AUTH
    assert ad.value.fallback_eligible is False

    # ThrottlingException -> retryable + fallback eligible, pre-dispatch
    throttled = ClientError(
        {"Error": {"Code": "ThrottlingException", "Message": "too fast"}},
        "Converse",
    )
    throttled_adapter = BedrockAdapter(
        client_factory=lambda _c, _t: _FakeBedrockRuntimeClient(error=throttled)
    )
    with pytest.raises(ProviderError) as th:
        await throttled_adapter.generate(_sample_req(), _iam_cred(), timeout_seconds=10.0)
    assert th.value.category == ErrorCategory.PROVIDER_RATE_LIMIT
    assert th.value.retryable is True
    assert th.value.fallback_eligible is True
    assert th.value.dispatch_confirmed is False

    # ConnectTimeoutError (pre-dispatch) vs ReadTimeoutError (post-dispatch ambiguous)
    conn_adapter = BedrockAdapter(
        client_factory=lambda _c, _t: _FakeBedrockRuntimeClient(
            error=ConnectTimeoutError(
                endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com"
            )
        )
    )
    with pytest.raises(ProviderError) as ct:
        await conn_adapter.generate(_sample_req(), _iam_cred(), timeout_seconds=10.0)
    assert ct.value.dispatch_confirmed is False
    assert ct.value.retryable is True

    read_adapter = BedrockAdapter(
        client_factory=lambda _c, _t: _FakeBedrockRuntimeClient(
            error=ReadTimeoutError(endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com")
        )
    )
    with pytest.raises(ProviderError) as rt:
        await read_adapter.generate(_sample_req(), _iam_cred(), timeout_seconds=10.0)
    assert rt.value.dispatch_confirmed is True
    assert rt.value.fallback_eligible is False

    # Unsupported model ceiling check
    big_req = NormalizedChatRequest(
        model="amazon.nova-lite-v1:0",
        messages=(ChatMessage(role="user", content="hi"),),
        max_tokens=99_999,
    )
    with pytest.raises(CapabilityUnsupportedError):
        await BedrockAdapter().generate(big_req, _iam_cred(), timeout_seconds=10.0)
