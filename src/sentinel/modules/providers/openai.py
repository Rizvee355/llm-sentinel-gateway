"""Native OpenAI provider adapter targeting the official OpenAI Chat Completions API.

Official API reference (verified 2026-12-21):
- Chat Completions: https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create/
- Streaming Events: https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events/
- Endpoints:
  - POST https://api.openai.com/v1/chat/completions
  - GET  https://api.openai.com/v1/models (model discovery)
- Auth: ``Authorization: Bearer <OPENAI_API_KEY>`` header (+ optional org/project headers).
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any, TypeGuard
from uuid import uuid4

import httpx

from sentinel.core.exceptions import (
    CapabilityUnsupportedError,
    ErrorCategory,
    PolicyDeniedError,
    ProviderError,
    ValidationError,
)
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import (
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedStreamChunk,
    ProviderHealthStatus,
)
from sentinel.core.models import ModelCapabilities, ProviderId, TokenUsage
from sentinel.modules.providers.security import validate_gemini_model_id, validate_provider_url
from sentinel.modules.providers.tool_normalization import (
    extract_openai_delta_tool_calls,
    extract_openai_tool_calls,
    serialize_openai_message,
)

OPENAI_ALLOWED_HOSTS: frozenset[str] = frozenset({"api.openai.com"})
OPENAI_BASE_URL = "https://api.openai.com/v1"

# Explicit per-model capability matrix: standard chat models vs reasoning models differ
# in parameter support (e.g. o3-mini / o4-mini do not accept custom temperature/top_p/stop).
DEFAULT_OPENAI_MODELS: dict[str, ModelCapabilities] = {
    "gpt-4.1": ModelCapabilities(
        provider=ProviderId.OPENAI.value,
        model_id="gpt-4.1",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_top_p=True,
        supports_stop=True,
        supports_structured_output=True,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        uses_max_completion_tokens=True,
        max_context_tokens=1_047_576,
        max_output_tokens=32_768,
    ),
    "gpt-4.1-mini": ModelCapabilities(
        provider=ProviderId.OPENAI.value,
        model_id="gpt-4.1-mini",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_top_p=True,
        supports_stop=True,
        supports_structured_output=True,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        uses_max_completion_tokens=True,
        max_context_tokens=1_047_576,
        max_output_tokens=32_768,
    ),
    "gpt-4o": ModelCapabilities(
        provider=ProviderId.OPENAI.value,
        model_id="gpt-4o",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_top_p=True,
        supports_stop=True,
        supports_structured_output=True,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        uses_max_completion_tokens=True,
        max_context_tokens=128_000,
        max_output_tokens=16_384,
    ),
    "gpt-4o-mini": ModelCapabilities(
        provider=ProviderId.OPENAI.value,
        model_id="gpt-4o-mini",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_top_p=True,
        supports_stop=True,
        supports_structured_output=True,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        uses_max_completion_tokens=True,
        max_context_tokens=128_000,
        max_output_tokens=16_384,
    ),
    "o4-mini": ModelCapabilities(
        provider=ProviderId.OPENAI.value,
        model_id="o4-mini",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=False,
        supports_top_p=False,
        supports_stop=False,
        supports_structured_output=True,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        uses_max_completion_tokens=True,
        max_context_tokens=200_000,
        max_output_tokens=100_000,
    ),
    "o3-mini": ModelCapabilities(
        provider=ProviderId.OPENAI.value,
        model_id="o3-mini",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=False,
        supports_top_p=False,
        supports_stop=False,
        supports_structured_output=True,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        uses_max_completion_tokens=True,
        max_context_tokens=200_000,
        max_output_tokens=100_000,
    ),
}


class OpenAIAdapter:
    """Native async adapter for the official OpenAI API with SSRF host pinning."""

    def __init__(
        self,
        *,
        base_url: str = OPENAI_BASE_URL,
        organization: str | None = None,
        project: str | None = None,
        models: dict[str, ModelCapabilities] | None = None,
        http_client: httpx.AsyncClient | None = None,
        allowed_hosts: frozenset[str] = OPENAI_ALLOWED_HOSTS,
    ) -> None:
        self._allowed_hosts = allowed_hosts
        validate_provider_url(base_url, allowed_hosts=self._allowed_hosts)
        self._base_url = base_url.rstrip("/")
        self._organization = organization
        self._project = project
        self._models = dict(models) if models is not None else dict(DEFAULT_OPENAI_MODELS)
        self._http_client = http_client

    @property
    def provider_id(self) -> str:
        return ProviderId.OPENAI.value

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
        return self._models.get(model_id)

    def list_models(self) -> list[ModelCapabilities]:
        return list(self._models.values())

    def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(
            provider=ProviderId.OPENAI.value,
            configured=bool(self._models),
            detail=f"{len(self._models)} OpenAI models registered",
            provider_type="builtin",
            enabled=True,
        )

    def _validate_capabilities(self, request: NormalizedChatRequest) -> ModelCapabilities:
        validate_gemini_model_id(request.model)  # strict safe alphanumeric/.-_ identifier
        caps = self.get_model_metadata(request.model)
        if caps is None:
            raise CapabilityUnsupportedError(
                f"Model '{request.model}' is not enabled on the OpenAI adapter",
                code="model_not_supported",
            )
        if request.stream and not caps.supports_streaming:
            raise CapabilityUnsupportedError(
                f"Streaming is not supported for OpenAI model '{request.model}'"
            )
        if request.tools and not caps.supports_tools:
            raise CapabilityUnsupportedError(
                f"Tool calling is not supported for OpenAI model '{request.model}'"
            )
        if request.response_format is not None and not caps.supports_structured_output:
            raise CapabilityUnsupportedError(
                f"Structured output (response_format) is not supported for OpenAI model "
                f"'{request.model}'"
            )
        if request.temperature is not None and not caps.supports_temperature:
            raise CapabilityUnsupportedError(
                f"Custom temperature is not supported for OpenAI reasoning model '{request.model}'"
            )
        if request.top_p is not None and not caps.supports_top_p:
            raise CapabilityUnsupportedError(
                f"Custom top_p is not supported for OpenAI reasoning model '{request.model}'"
            )
        if request.stop and not caps.supports_stop:
            raise CapabilityUnsupportedError(
                f"Stop sequences are not supported for OpenAI reasoning model '{request.model}'"
            )
        if request.max_tokens > caps.max_output_tokens:
            raise CapabilityUnsupportedError(
                f"Requested max_tokens ({request.max_tokens}) exceeds OpenAI model "
                f"'{request.model}' output limit ({caps.max_output_tokens})"
            )
        return caps

    def _build_payload(
        self,
        request: NormalizedChatRequest,
        caps: ModelCapabilities,
        *,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [serialize_openai_message(m) for m in request.messages],
            "stream": stream,
        }
        if caps.uses_max_completion_tokens:
            payload["max_completion_tokens"] = request.max_tokens
        else:
            payload["max_tokens"] = request.max_tokens

        if stream and caps.supports_stream_usage:
            payload["stream_options"] = {"include_usage": True}

        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stop:
            payload["stop"] = list(request.stop)
        if request.tools:
            payload["tools"] = request.tools
            if request.tool_choice is not None:
                payload["tool_choice"] = request.tool_choice
        if request.response_format is not None:
            payload["response_format"] = request.response_format

        openai_ext = request.provider_extensions.get("openai")
        if isinstance(openai_ext, dict):
            for allowed_key in ("seed", "reasoning_effort", "user", "service_tier"):
                if allowed_key in openai_ext:
                    payload[allowed_key] = openai_ext[allowed_key]

        return payload

    def _build_headers(self, credentials: ResolvedCredential) -> dict[str, str]:
        if not credentials.api_key:
            raise ProviderError(
                "OpenAI API key is missing from resolved credentials",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_credentials_missing",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        headers: dict[str, str] = {
            "Authorization": f"Bearer {credentials.api_key}",
            "Content-Type": "application/json",
        }
        if self._organization:
            headers["OpenAI-Organization"] = self._organization
        if self._project:
            headers["OpenAI-Project"] = self._project
        return headers

    def _build_timeout(self, timeout_seconds: float) -> httpx.Timeout:
        connect_timeout = min(5.0, timeout_seconds / 2.0)
        return httpx.Timeout(
            connect=connect_timeout,
            read=timeout_seconds,
            write=min(10.0, timeout_seconds),
            pool=connect_timeout,
        )

    async def discover_models(
        self,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float = 15.0,
    ) -> list[str]:
        """Discover available OpenAI model IDs via GET /v1/models."""
        headers = self._build_headers(credentials)
        url = validate_provider_url(
            f"{self._base_url}/models",
            allowed_hosts=self._allowed_hosts,
        )
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._build_timeout(timeout_seconds),
            follow_redirects=False,
        )
        try:
            response = await client.get(
                url, headers=headers, timeout=self._build_timeout(timeout_seconds)
            )
        except Exception as exc:
            raise self.normalize_error(exc) from exc
        finally:
            if owns_client:
                await client.aclose()

        if 300 <= response.status_code < 400:
            raise PolicyDeniedError(
                "OpenAI endpoint attempted an HTTP redirect, which is blocked",
                code="ssrf_redirect_blocked",
            )
        if response.status_code >= 400:
            raise self._normalize_http_error(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                "OpenAI /models returned malformed JSON",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="provider_malformed_response",
                dispatch_confirmed=False,
            ) from exc

        items = data.get("data")
        if not isinstance(items, list):
            return []
        return sorted(
            str(item["id"])
            for item in items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        )

    async def generate(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> NormalizedChatResponse:
        caps = self._validate_capabilities(request)
        headers = self._build_headers(credentials)
        url = validate_provider_url(
            f"{self._base_url}/chat/completions",
            allowed_hosts=self._allowed_hosts,
        )
        payload = self._build_payload(request, caps, stream=False)

        start = time.perf_counter()
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._build_timeout(timeout_seconds),
            follow_redirects=False,
        )
        try:
            response = await client.post(
                url,
                json=payload,
                headers=headers,
                timeout=self._build_timeout(timeout_seconds),
            )
        except Exception as exc:
            raise self.normalize_error(exc) from exc
        finally:
            if owns_client:
                await client.aclose()

        latency_ms = int((time.perf_counter() - start) * 1000)

        if 300 <= response.status_code < 400:
            raise PolicyDeniedError(
                "OpenAI endpoint attempted an HTTP redirect, which is blocked",
                code="ssrf_redirect_blocked",
            )
        if response.status_code >= 400:
            raise self._normalize_http_error(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                "OpenAI returned malformed JSON response body",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="provider_malformed_response",
                upstream_status=response.status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            ) from exc

        choices = data.get("choices") or []
        first = choices[0] if isinstance(choices, list) and choices else {}
        message = first.get("message") if isinstance(first, dict) else {}
        content = str(message.get("content") or "") if isinstance(message, dict) else ""
        tool_calls = extract_openai_tool_calls(message)
        finish_reason = (
            str(first.get("finish_reason") or ("tool_calls" if tool_calls else "stop"))
            if isinstance(first, dict)
            else "stop"
        )

        return NormalizedChatResponse(
            id=str(data.get("id") or f"chatcmpl-{uuid4().hex[:24]}"),
            provider=ProviderId.OPENAI.value,
            model=str(data.get("model") or request.model),
            content=content,
            finish_reason=finish_reason,
            usage=self.normalize_usage(data),
            latency_ms=latency_ms,
            tool_calls=tool_calls,
            raw_provider_metadata={
                "openai_id": data.get("id"),
                "system_fingerprint": data.get("system_fingerprint"),
                "service_tier": data.get("service_tier"),
            },
        )

    async def stream(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> AsyncIterator[NormalizedStreamChunk]:
        caps = self._validate_capabilities(request)
        headers = {**self._build_headers(credentials), "Accept": "text/event-stream"}
        url = validate_provider_url(
            f"{self._base_url}/chat/completions",
            allowed_hosts=self._allowed_hosts,
        )
        payload = self._build_payload(request, caps, stream=True)

        chunk_id = f"chatcmpl-{uuid4().hex[:24]}"
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._build_timeout(timeout_seconds),
            follow_redirects=False,
        )
        last_usage: TokenUsage | None = None
        last_finish_reason: str | None = None
        received_any_event = False

        try:
            async with client.stream(
                "POST",
                url,
                json=payload,
                headers=headers,
                timeout=self._build_timeout(timeout_seconds),
            ) as response:
                if 300 <= response.status_code < 400:
                    raise PolicyDeniedError(
                        "OpenAI stream endpoint attempted an HTTP redirect, which is blocked",
                        code="ssrf_redirect_blocked",
                    )
                if response.status_code >= 400:
                    await response.aread()
                    raise self._normalize_http_error(response)

                async for line in response.aiter_lines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith(":"):
                        continue
                    if not stripped.startswith("data:"):
                        continue
                    raw_data = stripped[5:].strip()
                    if not raw_data:
                        continue
                    if raw_data == "[DONE]":
                        break

                    try:
                        event_data = json.loads(raw_data)
                    except ValueError as exc:
                        raise ProviderError(
                            "OpenAI stream returned malformed JSON event",
                            provider=ProviderId.OPENAI.value,
                            category=ErrorCategory.PROVIDER_UNKNOWN,
                            code="provider_malformed_stream",
                            retryable=False,
                            fallback_eligible=False,
                            dispatch_confirmed=True,
                        ) from exc

                    received_any_event = True
                    if isinstance(event_data.get("id"), str):
                        chunk_id = event_data["id"]

                    usage = self.normalize_usage(event_data)
                    if usage.is_complete:
                        last_usage = usage

                    choices = event_data.get("choices") or []
                    if isinstance(choices, list) and choices:
                        first = choices[0] if isinstance(choices[0], dict) else {}
                        raw_delta = first.get("delta")
                        delta = raw_delta if isinstance(raw_delta, dict) else {}
                        finish = first.get("finish_reason")
                        if finish:
                            last_finish_reason = str(finish)
                        delta_text = delta.get("content")
                        delta_tc = extract_openai_delta_tool_calls(delta)
                        if (isinstance(delta_text, str) and delta_text) or delta_tc:
                            yield NormalizedStreamChunk(
                                id=chunk_id,
                                provider=ProviderId.OPENAI.value,
                                model=request.model,
                                delta_content=delta_text if isinstance(delta_text, str) else "",
                                finish_reason=None,
                                usage=None,
                                is_final=False,
                                delta_tool_calls=delta_tc,
                            )

            yield NormalizedStreamChunk(
                id=chunk_id,
                provider=ProviderId.OPENAI.value,
                model=request.model,
                delta_content="",
                finish_reason=last_finish_reason or "stop",
                usage=last_usage,
                is_final=True,
            )
        except (ProviderError, PolicyDeniedError, ValidationError):
            raise
        except Exception as exc:
            raise self.normalize_error(exc, dispatch_confirmed=received_any_event) from exc
        finally:
            if owns_client:
                await client.aclose()

    def normalize_usage(self, raw_payload: dict[str, Any]) -> TokenUsage:
        usage = raw_payload.get("usage")
        if not isinstance(usage, dict):
            return TokenUsage(prompt_tokens=None, completion_tokens=None, total_tokens=None)

        prompt_raw = usage.get("prompt_tokens")
        completion_raw = usage.get("completion_tokens")
        total_raw = usage.get("total_tokens")

        if not _is_non_negative_int(prompt_raw) or not _is_non_negative_int(completion_raw):
            return TokenUsage(
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                raw_metadata={"malformed": True},
            )

        total_tokens = total_raw if _is_non_negative_int(total_raw) else prompt_raw + completion_raw

        prompt_details = usage.get("prompt_tokens_details")
        cached_raw = (
            prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else None
        )
        cached_tokens = cached_raw if _is_non_negative_int(cached_raw) else None

        completion_details = usage.get("completion_tokens_details")
        reasoning_raw = (
            completion_details.get("reasoning_tokens")
            if isinstance(completion_details, dict)
            else None
        )
        reasoning_tokens = reasoning_raw if _is_non_negative_int(reasoning_raw) else None

        raw_meta: dict[str, Any] = {
            "prompt_tokens": prompt_raw,
            "completion_tokens": completion_raw,
            "total_tokens": total_tokens,
        }
        if cached_tokens is not None:
            raw_meta["cached_tokens"] = cached_tokens
        if reasoning_tokens is not None:
            raw_meta["reasoning_tokens"] = reasoning_tokens

        return TokenUsage(
            prompt_tokens=prompt_raw,
            completion_tokens=completion_raw,
            total_tokens=total_tokens,
            cache_read_input_tokens=cached_tokens,
            reasoning_tokens=reasoning_tokens,
            raw_metadata=raw_meta,
        )

    def normalize_error(
        self,
        error: Exception,
        *,
        dispatch_confirmed: bool = False,
    ) -> ProviderError:
        if isinstance(error, ProviderError):
            return error
        if isinstance(error, (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout)):
            return ProviderError(
                "Could not connect to OpenAI API before request dispatch",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_TIMEOUT_PRE_DISPATCH,
                code="provider_connect_timeout",
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if isinstance(
            error,
            (httpx.ReadTimeout, httpx.WriteTimeout, httpx.RemoteProtocolError, httpx.ReadError),
        ):
            return ProviderError(
                "OpenAI API timed out or disconnected after request dispatch; outcome is ambiguous",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH,
                code="provider_read_timeout",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Unexpected OpenAI transport error ({type(error).__name__})",
            provider=ProviderId.OPENAI.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="provider_transport_error",
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=dispatch_confirmed,
        )

    def _normalize_http_error(self, response: httpx.Response) -> ProviderError:
        status_code = response.status_code
        if status_code in (401, 403):
            return ProviderError(
                "OpenAI authentication or permission error",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_auth_failed",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code in (400, 404, 422):
            return ProviderError(
                f"OpenAI rejected request as invalid (HTTP {status_code})",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_INVALID_REQUEST,
                code="provider_invalid_request",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code == 429:
            return ProviderError(
                "OpenAI upstream rate limit or quota exceeded",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_RATE_LIMIT,
                code="provider_rate_limited",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code == 503:
            return ProviderError(
                "OpenAI upstream service temporarily unavailable",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                code="provider_unavailable",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code in (500, 502, 504):
            return ProviderError(
                f"OpenAI upstream transient server error ({status_code})",
                provider=ProviderId.OPENAI.value,
                category=ErrorCategory.PROVIDER_TRANSIENT,
                code="provider_server_error",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"OpenAI returned unexpected status ({status_code})",
            provider=ProviderId.OPENAI.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="provider_unexpected_status",
            upstream_status=status_code,
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=True,
        )


def _is_non_negative_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
