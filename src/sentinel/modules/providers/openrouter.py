"""OpenRouter provider adapter preserving provider/model slugs and routing semantics.

Official API reference (verified 2026-12-21):
- https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion
- https://openrouter.ai/docs/api_reference/streaming
- https://openrouter.ai/docs/api_reference/errors-and-debugging
- Endpoint: POST https://openrouter.ai/api/v1/chat/completions
- Auth: ``Authorization: Bearer <OPENROUTER_API_KEY>`` header.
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
from sentinel.modules.providers.security import (
    validate_openrouter_model_id,
    validate_provider_url,
)
from sentinel.modules.providers.tool_normalization import (
    extract_openai_delta_tool_calls,
    extract_openai_tool_calls,
    serialize_openai_message,
)

OPENROUTER_ALLOWED_HOSTS: frozenset[str] = frozenset({"openrouter.ai"})
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

DEFAULT_OPENROUTER_MODELS: dict[str, ModelCapabilities] = {
    "openai/gpt-4o-mini": ModelCapabilities(
        provider=ProviderId.OPENROUTER,
        model_id="openai/gpt-4o-mini",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=128_000,
        max_output_tokens=16_384,
    ),
    "anthropic/claude-3.5-sonnet": ModelCapabilities(
        provider=ProviderId.OPENROUTER,
        model_id="anthropic/claude-3.5-sonnet",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=200_000,
        max_output_tokens=8_192,
    ),
    "google/gemini-2.5-flash": ModelCapabilities(
        provider=ProviderId.OPENROUTER,
        model_id="google/gemini-2.5-flash",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=1_048_576,
        max_output_tokens=65_536,
    ),
    "meta-llama/llama-3.3-70b-instruct": ModelCapabilities(
        provider=ProviderId.OPENROUTER,
        model_id="meta-llama/llama-3.3-70b-instruct",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=131_072,
        max_output_tokens=8_192,
    ),
}


class OpenRouterAdapter:
    """Async adapter for OpenRouter Chat Completions API with SSRF host pinning."""

    def __init__(
        self,
        *,
        base_url: str = OPENROUTER_BASE_URL,
        site_url: str = "https://localhost",
        app_name: str = "llm-sentinel-gateway",
        models: dict[str, ModelCapabilities] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        validate_provider_url(base_url, allowed_hosts=OPENROUTER_ALLOWED_HOSTS)
        self._base_url = base_url.rstrip("/")
        self._site_url = site_url
        self._app_name = app_name
        self._models = dict(models) if models is not None else dict(DEFAULT_OPENROUTER_MODELS)
        self._http_client = http_client

    @property
    def provider_id(self) -> ProviderId:
        return ProviderId.OPENROUTER

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
        return self._models.get(model_id)

    def list_models(self) -> list[ModelCapabilities]:
        return list(self._models.values())

    def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(
            provider=ProviderId.OPENROUTER,
            configured=bool(self._models),
            detail=f"{len(self._models)} OpenRouter models registered",
        )

    def _validate_capabilities(self, request: NormalizedChatRequest) -> ModelCapabilities:
        validate_openrouter_model_id(request.model)
        caps = self.get_model_metadata(request.model)
        if caps is None:
            raise CapabilityUnsupportedError(
                f"Model '{request.model}' is not enabled on the OpenRouter adapter",
                code="model_not_supported",
            )
        if request.stream and not caps.supports_streaming:
            raise CapabilityUnsupportedError(
                f"Streaming is not supported for OpenRouter model '{request.model}'"
            )
        if request.tools and not caps.supports_tools:
            raise CapabilityUnsupportedError(
                f"Tool calling is not enabled for OpenRouter model '{request.model}'"
            )
        if request.max_tokens > caps.max_output_tokens:
            raise CapabilityUnsupportedError(
                f"Requested max_tokens ({request.max_tokens}) exceeds OpenRouter model "
                f"'{request.model}' limit ({caps.max_output_tokens})"
            )
        return caps

    def _build_payload(self, request: NormalizedChatRequest, *, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": [serialize_openai_message(m) for m in request.messages],
            "max_tokens": request.max_tokens,
            "stream": stream,
        }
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

        # Preserve OpenRouter-specific routing preferences explicitly without overriding `models`
        # fallback array unless explicitly configured under openrouter extension.
        or_ext = request.provider_extensions.get("openrouter")
        if isinstance(or_ext, dict):
            for allowed_key in ("provider", "transforms", "route"):
                if allowed_key in or_ext:
                    payload[allowed_key] = or_ext[allowed_key]

        return payload

    def _build_headers(self, credentials: ResolvedCredential) -> dict[str, str]:
        if not credentials.api_key:
            raise ProviderError(
                "OpenRouter API key is missing from resolved credentials",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_credentials_missing",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        return {
            "Authorization": f"Bearer {credentials.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self._site_url,
            "X-Title": self._app_name,
        }

    def _build_timeout(self, timeout_seconds: float) -> httpx.Timeout:
        connect_timeout = min(5.0, timeout_seconds / 2.0)
        return httpx.Timeout(
            connect=connect_timeout,
            read=timeout_seconds,
            write=min(10.0, timeout_seconds),
            pool=connect_timeout,
        )

    async def generate(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> NormalizedChatResponse:
        self._validate_capabilities(request)
        headers = self._build_headers(credentials)
        url = validate_provider_url(
            f"{self._base_url}/chat/completions",
            allowed_hosts=OPENROUTER_ALLOWED_HOSTS,
        )
        payload = self._build_payload(request, stream=False)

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

        if response.status_code >= 400:
            raise self._normalize_http_error(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                "OpenRouter returned malformed JSON response body",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="provider_malformed_response",
                upstream_status=response.status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            ) from exc

        if isinstance(data.get("error"), dict):
            raise self._normalize_body_error(data["error"], dispatch_confirmed=True)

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
            provider=ProviderId.OPENROUTER,
            model=str(data.get("model") or request.model),
            content=content,
            finish_reason=finish_reason,
            usage=self.normalize_usage(data),
            latency_ms=latency_ms,
            tool_calls=tool_calls,
            raw_provider_metadata={
                "openrouter_id": data.get("id"),
                "served_model": data.get("model"),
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
        headers = {**self._build_headers(credentials), "Accept": "text/event-stream"}
        url = validate_provider_url(
            f"{self._base_url}/chat/completions",
            allowed_hosts=OPENROUTER_ALLOWED_HOSTS,
        )
        payload = self._build_payload(request, stream=True)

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
                if response.status_code >= 400:
                    await response.aread()
                    raise self._normalize_http_error(response)

                async for line in response.aiter_lines():
                    stripped = line.strip()
                    # OpenRouter sends SSE comments like `: OPENROUTER PROCESSING`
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
                            "OpenRouter stream returned malformed JSON event",
                            provider=ProviderId.OPENROUTER.value,
                            category=ErrorCategory.PROVIDER_UNKNOWN,
                            code="provider_malformed_stream",
                            retryable=False,
                            fallback_eligible=False,
                            dispatch_confirmed=True,
                        ) from exc

                    received_any_event = True
                    if isinstance(event_data.get("error"), dict):
                        raise self._normalize_body_error(
                            event_data["error"], dispatch_confirmed=True
                        )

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
                                provider=ProviderId.OPENROUTER,
                                model=request.model,
                                delta_content=delta_text if isinstance(delta_text, str) else "",
                                finish_reason=None,
                                usage=None,
                                is_final=False,
                                delta_tool_calls=delta_tc,
                            )

            yield NormalizedStreamChunk(
                id=chunk_id,
                provider=ProviderId.OPENROUTER,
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
        raw_meta: dict[str, Any] = {
            "prompt_tokens": prompt_raw,
            "completion_tokens": completion_raw,
            "total_tokens": total_tokens,
        }
        if "cost" in usage:
            raw_meta["provider_reported_cost"] = usage["cost"]

        return TokenUsage(
            prompt_tokens=prompt_raw,
            completion_tokens=completion_raw,
            total_tokens=total_tokens,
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
                "Could not connect to OpenRouter before request dispatch",
                provider=ProviderId.OPENROUTER.value,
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
                "OpenRouter timed out or disconnected after request dispatch; outcome is ambiguous",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH,
                code="provider_read_timeout",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Unexpected OpenRouter transport error ({type(error).__name__})",
            provider=ProviderId.OPENROUTER.value,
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
                "OpenRouter authentication or permission error",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_auth_failed",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code in (400, 402, 404, 422):
            return ProviderError(
                f"OpenRouter rejected request (HTTP {status_code})",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_INVALID_REQUEST,
                code="provider_invalid_request",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code == 429:
            return ProviderError(
                "OpenRouter upstream rate limit exceeded",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_RATE_LIMIT,
                code="provider_rate_limited",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code == 503:
            return ProviderError(
                "OpenRouter upstream service unavailable",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                code="provider_unavailable",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code in (500, 502, 504):
            return ProviderError(
                f"OpenRouter upstream server error ({status_code})",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_TRANSIENT,
                code="provider_server_error",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"OpenRouter returned unexpected status ({status_code})",
            provider=ProviderId.OPENROUTER.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="provider_unexpected_status",
            upstream_status=status_code,
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=True,
        )

    def _normalize_body_error(
        self, error_obj: dict[str, Any], *, dispatch_confirmed: bool
    ) -> ProviderError:
        code = error_obj.get("code")
        code_int = code if isinstance(code, int) else None
        if code_int in (401, 403):
            return ProviderError(
                "OpenRouter upstream authentication error",
                provider=ProviderId.OPENROUTER.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_auth_failed",
                upstream_status=code_int,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=dispatch_confirmed,
            )
        return ProviderError(
            "OpenRouter returned mid-stream or body provider error",
            provider=ProviderId.OPENROUTER.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="openrouter_body_error",
            upstream_status=code_int,
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=dispatch_confirmed,
        )


def _is_non_negative_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
