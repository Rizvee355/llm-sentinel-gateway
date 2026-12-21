"""AWS Bedrock provider adapter using the official Converse and ConverseStream APIs.

Official API reference (verified 2026-12-21):
- https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html
- https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_ConverseStream.html
- https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/converse_stream.html

Authentication:
- Uses AWS IAM / standard boto3 default credential chain (environment, shared profile,
  ECS/EC2/IRSA role) by default so operators never need to paste static AWS secrets.
- Disables hidden botocore retries (``max_attempts=1``) so Sentinel's deterministic retry
  and budget reservation engine controls every upstream attempt.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, TypeGuard
from uuid import uuid4

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    PartialCredentialsError,
    ReadTimeoutError,
)

from sentinel.core.exceptions import (
    CapabilityUnsupportedError,
    ErrorCategory,
    PolicyDeniedError,
    ProviderError,
)
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import (
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedStreamChunk,
    ProviderHealthStatus,
)
from sentinel.core.models import ModelCapabilities, ProviderId, TokenUsage
from sentinel.modules.providers.security import validate_bedrock_model_id

_AWS_REGION_PATTERN = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d+$")

DEFAULT_BEDROCK_MODELS: dict[str, ModelCapabilities] = {
    "anthropic.claude-3-5-sonnet-20241022-v2:0": ModelCapabilities(
        provider=ProviderId.BEDROCK,
        model_id="anthropic.claude-3-5-sonnet-20241022-v2:0",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=200_000,
        max_output_tokens=8_192,
    ),
    "anthropic.claude-3-5-haiku-20241022-v1:0": ModelCapabilities(
        provider=ProviderId.BEDROCK,
        model_id="anthropic.claude-3-5-haiku-20241022-v1:0",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=200_000,
        max_output_tokens=8_192,
    ),
    "amazon.nova-pro-v1:0": ModelCapabilities(
        provider=ProviderId.BEDROCK,
        model_id="amazon.nova-pro-v1:0",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=300_000,
        max_output_tokens=5_120,
    ),
    "amazon.nova-lite-v1:0": ModelCapabilities(
        provider=ProviderId.BEDROCK,
        model_id="amazon.nova-lite-v1:0",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=300_000,
        max_output_tokens=5_120,
    ),
}

_STOP_REASON_MAP: dict[str, str] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "guardrail_intervened": "content_filter",
    "content_filtered": "content_filter",
}


class BedrockAdapter:
    """Async wrapper over AWS Bedrock Runtime Converse & ConverseStream APIs."""

    def __init__(
        self,
        *,
        default_region: str = "us-east-1",
        models: dict[str, ModelCapabilities] | None = None,
        client_factory: Callable[[ResolvedCredential, float], Any] | None = None,
    ) -> None:
        self._validate_region(default_region)
        self._default_region = default_region
        self._models = dict(models) if models is not None else dict(DEFAULT_BEDROCK_MODELS)
        self._client_factory = client_factory

    @property
    def provider_id(self) -> ProviderId:
        return ProviderId.BEDROCK

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
        return self._models.get(model_id)

    def list_models(self) -> list[ModelCapabilities]:
        return list(self._models.values())

    def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(
            provider=ProviderId.BEDROCK,
            configured=bool(self._models),
            detail=(
                f"{len(self._models)} Bedrock Converse models registered ({self._default_region})"
            ),
        )

    @staticmethod
    def _validate_region(region: str) -> str:
        if not _AWS_REGION_PATTERN.match(region):
            raise PolicyDeniedError(
                f"Invalid AWS Bedrock region identifier: '{region}'",
                code="invalid_aws_region",
            )
        return region

    def _validate_capabilities(self, request: NormalizedChatRequest) -> ModelCapabilities:
        validate_bedrock_model_id(request.model)
        caps = self.get_model_metadata(request.model)
        if caps is None:
            raise CapabilityUnsupportedError(
                f"Model '{request.model}' is not enabled on the AWS Bedrock adapter",
                code="model_not_supported",
            )
        if request.stream and not caps.supports_streaming:
            raise CapabilityUnsupportedError(
                f"Streaming is not supported for Bedrock model '{request.model}'"
            )
        if request.tools and not caps.supports_tools:
            raise CapabilityUnsupportedError(
                f"Tool calling is not enabled for Bedrock model '{request.model}' in v0.1.0"
            )
        if request.max_tokens > caps.max_output_tokens:
            raise CapabilityUnsupportedError(
                f"Requested max_tokens ({request.max_tokens}) exceeds Bedrock model "
                f"'{request.model}' limit ({caps.max_output_tokens})"
            )
        return caps

    def _build_converse_kwargs(self, request: NormalizedChatRequest) -> dict[str, Any]:
        system_blocks: list[dict[str, str]] = []
        messages: list[dict[str, Any]] = []

        for msg in request.messages:
            if msg.role == "system":
                system_blocks.append({"text": msg.content})
            elif msg.role in ("user", "assistant"):
                messages.append({"role": msg.role, "content": [{"text": msg.content}]})
            else:
                raise CapabilityUnsupportedError(
                    f"Message role '{msg.role}' is not supported by Bedrock Converse adapter"
                )

        if not messages:
            raise CapabilityUnsupportedError(
                "AWS Bedrock Converse requests require at least one user or assistant message"
            )

        inference_config: dict[str, Any] = {"maxTokens": request.max_tokens}
        if request.temperature is not None:
            inference_config["temperature"] = request.temperature
        if request.top_p is not None:
            inference_config["topP"] = request.top_p
        if request.stop:
            inference_config["stopSequences"] = list(request.stop)

        kwargs: dict[str, Any] = {
            "modelId": request.model,
            "messages": messages,
            "inferenceConfig": inference_config,
        }
        if system_blocks:
            kwargs["system"] = system_blocks

        bedrock_ext = request.provider_extensions.get("bedrock")
        if isinstance(bedrock_ext, dict):
            for allowed_key in ("additionalModelRequestFields", "guardrailConfig"):
                if allowed_key in bedrock_ext:
                    kwargs[allowed_key] = bedrock_ext[allowed_key]

        return kwargs

    def _build_client(self, credentials: ResolvedCredential, timeout_seconds: float) -> Any:
        if self._client_factory is not None:
            return self._client_factory(credentials, timeout_seconds)

        region = self._validate_region(credentials.aws_region or self._default_region)
        boto_cfg = BotoConfig(
            region_name=region,
            connect_timeout=min(5.0, timeout_seconds / 2.0),
            read_timeout=timeout_seconds,
            # Disable botocore internal retries so Sentinel's budget/routing controls retries
            retries={"max_attempts": 1, "mode": "standard"},
        )

        if credentials.use_default_aws_chain:
            session = boto3.Session(
                region_name=region,
                profile_name=credentials.aws_profile,
            )
            return session.client("bedrock-runtime", config=boto_cfg)

        if not credentials.aws_access_key_id or not credentials.aws_secret_access_key:
            raise ProviderError(
                "AWS Bedrock credentials missing (enable IAM default chain or provide vault keys)",
                provider=ProviderId.BEDROCK.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_credentials_missing",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )

        session = boto3.Session(
            aws_access_key_id=credentials.aws_access_key_id,
            aws_secret_access_key=credentials.aws_secret_access_key,
            aws_session_token=credentials.aws_session_token,
            region_name=region,
        )
        return session.client("bedrock-runtime", config=boto_cfg)

    async def generate(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> NormalizedChatResponse:
        self._validate_capabilities(request)
        kwargs = self._build_converse_kwargs(request)
        client = self._build_client(credentials, timeout_seconds)

        start = time.perf_counter()
        try:
            raw = await asyncio.to_thread(client.converse, **kwargs)
        except Exception as exc:
            raise self.normalize_error(exc) from exc
        latency_ms = int((time.perf_counter() - start) * 1000)

        output = raw.get("output") if isinstance(raw, dict) else {}
        message = output.get("message") if isinstance(output, dict) else {}
        content_blocks = message.get("content") if isinstance(message, dict) else []
        texts: list[str] = []
        if isinstance(content_blocks, list):
            for block in content_blocks:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    texts.append(block["text"])

        raw_stop = raw.get("stopReason") if isinstance(raw, dict) else None
        finish_reason = _STOP_REASON_MAP.get(str(raw_stop), "stop") if raw_stop else "stop"
        usage = self.normalize_usage(raw if isinstance(raw, dict) else {})

        return NormalizedChatResponse(
            id=f"chatcmpl-{uuid4().hex[:24]}",
            provider=ProviderId.BEDROCK,
            model=request.model,
            content="".join(texts),
            finish_reason=finish_reason,
            usage=usage,
            latency_ms=latency_ms,
            raw_provider_metadata={
                "stopReason": raw_stop,
                "metrics": raw.get("metrics") if isinstance(raw, dict) else None,
            },
        )

    async def stream(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> AsyncIterator[NormalizedStreamChunk]:
        self._validate_capabilities(request)
        kwargs = self._build_converse_kwargs(request)
        client = self._build_client(credentials, timeout_seconds)

        chunk_id = f"chatcmpl-{uuid4().hex[:24]}"
        received_any_event = False
        last_finish_reason: str | None = None
        last_usage: TokenUsage | None = None

        try:
            raw = await asyncio.to_thread(client.converse_stream, **kwargs)
            event_stream = raw.get("stream") if isinstance(raw, dict) else None
            if event_stream is None:
                raise ProviderError(
                    "Bedrock ConverseStream response omitted event stream",
                    provider=ProviderId.BEDROCK.value,
                    category=ErrorCategory.PROVIDER_UNKNOWN,
                    code="provider_malformed_stream",
                    dispatch_confirmed=True,
                )

            iterator = iter(event_stream)
            while True:
                event = await asyncio.to_thread(next, iterator, None)
                if event is None:
                    break
                received_any_event = True

                if "contentBlockDelta" in event:
                    delta = event["contentBlockDelta"].get("delta", {})
                    delta_text = delta.get("text")
                    if isinstance(delta_text, str) and delta_text:
                        yield NormalizedStreamChunk(
                            id=chunk_id,
                            provider=ProviderId.BEDROCK,
                            model=request.model,
                            delta_content=delta_text,
                            finish_reason=None,
                            usage=None,
                            is_final=False,
                        )
                elif "messageStop" in event:
                    raw_stop = event["messageStop"].get("stopReason")
                    if raw_stop:
                        last_finish_reason = _STOP_REASON_MAP.get(str(raw_stop), "stop")
                elif "metadata" in event:
                    meta = event["metadata"]
                    if isinstance(meta, dict):
                        usage = self.normalize_usage(meta)
                        if usage.is_complete:
                            last_usage = usage

            yield NormalizedStreamChunk(
                id=chunk_id,
                provider=ProviderId.BEDROCK,
                model=request.model,
                delta_content="",
                finish_reason=last_finish_reason or "stop",
                usage=last_usage,
                is_final=True,
            )
        except ProviderError:
            raise
        except Exception as exc:
            raise self.normalize_error(exc, dispatch_confirmed=received_any_event) from exc

    def normalize_usage(self, raw_payload: dict[str, Any]) -> TokenUsage:
        usage = raw_payload.get("usage")
        if not isinstance(usage, dict):
            return TokenUsage(prompt_tokens=None, completion_tokens=None, total_tokens=None)

        input_raw = usage.get("inputTokens")
        output_raw = usage.get("outputTokens")
        total_raw = usage.get("totalTokens")

        if not _is_non_negative_int(input_raw) or not _is_non_negative_int(output_raw):
            return TokenUsage(
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                raw_metadata={"malformed": True},
            )

        total_tokens = total_raw if _is_non_negative_int(total_raw) else input_raw + output_raw
        return TokenUsage(
            prompt_tokens=input_raw,
            completion_tokens=output_raw,
            total_tokens=total_tokens,
            raw_metadata={
                "inputTokens": input_raw,
                "outputTokens": output_raw,
                "totalTokens": total_tokens,
            },
        )

    def normalize_error(
        self,
        error: Exception,
        *,
        dispatch_confirmed: bool = False,
    ) -> ProviderError:
        if isinstance(error, ProviderError):
            return error

        if isinstance(error, (NoCredentialsError, PartialCredentialsError)):
            return ProviderError(
                "AWS Bedrock IAM credentials not found in default credential chain",
                provider=ProviderId.BEDROCK.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="aws_credentials_unavailable",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )

        if isinstance(error, (ConnectTimeoutError, EndpointConnectionError)):
            return ProviderError(
                "Could not connect to AWS Bedrock endpoint before request dispatch",
                provider=ProviderId.BEDROCK.value,
                category=ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH,
                code="provider_connect_timeout",
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )

        if isinstance(error, ReadTimeoutError):
            return ProviderError(
                "AWS Bedrock read timed out after request dispatch; outcome is ambiguous",
                provider=ProviderId.BEDROCK.value,
                category=ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH,
                code="provider_read_timeout",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            )

        if isinstance(error, ClientError):
            err_body = error.response.get("Error", {})
            err_code = str(err_body.get("Code", "Unknown"))
            http_status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            status_int = http_status if isinstance(http_status, int) else None

            if err_code in (
                "AccessDeniedException",
                "UnrecognizedClientException",
                "ExpiredTokenException",
                "InvalidSignatureException",
            ):
                return ProviderError(
                    f"AWS Bedrock authorization failed ({err_code})",
                    provider=ProviderId.BEDROCK.value,
                    category=ErrorCategory.PROVIDER_AUTH,
                    code="provider_auth_failed",
                    upstream_status=status_int,
                    retryable=False,
                    fallback_eligible=False,
                    dispatch_confirmed=False,
                )
            if err_code in ("ValidationException", "ResourceNotFoundException"):
                return ProviderError(
                    f"AWS Bedrock rejected invalid request ({err_code})",
                    provider=ProviderId.BEDROCK.value,
                    category=ErrorCategory.PROVIDER_INVALID_REQUEST,
                    code="provider_invalid_request",
                    upstream_status=status_int,
                    retryable=False,
                    fallback_eligible=False,
                    dispatch_confirmed=False,
                )
            if err_code in ("ThrottlingException", "TooManyRequestsException"):
                return ProviderError(
                    "AWS Bedrock upstream throttling limit reached",
                    provider=ProviderId.BEDROCK.value,
                    category=ErrorCategory.PROVIDER_RATE_LIMIT,
                    code="provider_rate_limited",
                    upstream_status=status_int or 429,
                    retryable=True,
                    fallback_eligible=True,
                    dispatch_confirmed=False,
                )
            if err_code in ("ServiceUnavailableException", "ModelNotReadyException"):
                return ProviderError(
                    f"AWS Bedrock service temporarily unavailable ({err_code})",
                    provider=ProviderId.BEDROCK.value,
                    category=ErrorCategory.PROVIDER_UNAVAILABLE,
                    code="provider_unavailable",
                    upstream_status=status_int or 503,
                    retryable=True,
                    fallback_eligible=True,
                    dispatch_confirmed=False,
                )
            if err_code in ("InternalServerException", "ModelTimeoutException"):
                return ProviderError(
                    f"AWS Bedrock transient server/model error ({err_code})",
                    provider=ProviderId.BEDROCK.value,
                    category=ErrorCategory.PROVIDER_TRANSIENT,
                    code="provider_server_error",
                    upstream_status=status_int or 500,
                    retryable=True,
                    fallback_eligible=True,
                    dispatch_confirmed=True,
                )

        return ProviderError(
            f"Unexpected AWS Bedrock error ({type(error).__name__})",
            provider=ProviderId.BEDROCK.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="provider_transport_error",
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=dispatch_confirmed,
        )


def _is_non_negative_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
