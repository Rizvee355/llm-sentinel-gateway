"""Configurable Custom OpenAI-Compatible provider adapter with SSRF & capability enforcement."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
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
from sentinel.core.models import ModelCapabilities, TokenUsage, validate_provider_key
from sentinel.modules.providers.ssrf import (
    CustomEndpointPolicy,
    ValidatedEndpoint,
    resolve_and_validate_custom_endpoint,
    validate_custom_headers,
)
from sentinel.modules.providers.tool_normalization import (
    extract_openai_delta_tool_calls,
    extract_openai_tool_calls,
    serialize_openai_message,
)


@dataclass(frozen=True, slots=True)
class CustomProviderConfig:
    """Validated runtime configuration for a custom OpenAI-compatible provider."""

    provider_id: str
    display_name: str
    base_url: str
    default_model: str
    models: tuple[ModelCapabilities, ...]
    custom_headers: dict[str, str] = field(default_factory=dict)
    attribution: dict[str, str] = field(default_factory=dict)
    timeout_seconds: float = 30.0
    requires_api_key: bool = True
    allow_insecure_http: bool = False
    allow_private_network: bool = False
    enabled: bool = True
    supports_streaming: bool = True
    supports_usage_reporting: bool = True
    supports_model_discovery: bool = True
    supports_tools: bool = False
    supports_structured_output: bool = False


class CustomOpenAICompatibleAdapter:
    """Adapter for operator-configured OpenAI-compatible endpoints (e.g. Ollama, vLLM, private API).

    Enforces:
    - Per-request DNS validation & IP pinning (mitigating DNS rebinding).
    - Zero HTTP redirects (``follow_redirects=False`` + explicit 3xx rejection).
    - Strict capability checks (never assumes all compatible servers support identical features).
    - Optional API key resolution through the standard ``CredentialResolver`` pipeline.
    - Honest missing-usage handling (never coerces missing/malformed usage to zero).
    """

    def __init__(
        self,
        config: CustomProviderConfig,
        *,
        endpoint_policy: CustomEndpointPolicy,
        http_client: httpx.AsyncClient | None = None,
        resolver_fn: Callable[..., list[Any]] | None = None,
    ) -> None:
        self._provider_id = validate_provider_key(config.provider_id)
        self._config = config
        self._endpoint_policy = endpoint_policy
        self._http_client = http_client
        self._resolver_fn = resolver_fn
        self._validated_headers = validate_custom_headers(config.custom_headers)
        self._models: dict[str, ModelCapabilities] = {m.model_id: m for m in config.models}

        # Validate attribution headers through the exact same header sanitizer
        attr_headers: dict[str, str] = {}
        if config.attribution.get("site_url"):
            attr_headers["HTTP-Referer"] = config.attribution["site_url"]
        if config.attribution.get("app_name"):
            attr_headers["X-Title"] = config.attribution["app_name"]
        self._attribution_headers = validate_custom_headers(attr_headers)

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def requires_api_key(self) -> bool:
        return self._config.requires_api_key

    @property
    def config(self) -> CustomProviderConfig:
        return self._config

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
        if not self._config.enabled:
            return None
        return self._models.get(model_id)

    def list_models(self) -> list[ModelCapabilities]:
        if not self._config.enabled:
            return []
        return list(self._models.values())

    def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(
            provider=self._provider_id,
            configured=bool(self._models),
            detail=(
                f"{self._config.display_name}: {len(self._models)} model(s), "
                f"enabled={self._config.enabled}"
            ),
            provider_type="custom_openai_compatible",
            enabled=self._config.enabled,
        )

    def _validate_enabled_and_capabilities(
        self, request: NormalizedChatRequest
    ) -> ModelCapabilities:
        if not self._config.enabled:
            raise PolicyDeniedError(
                f"Custom provider '{self._provider_id}' is currently disabled",
                code="provider_disabled",
            )
        caps = self._models.get(request.model)
        if caps is None:
            raise CapabilityUnsupportedError(
                f"Model '{request.model}' is not configured on custom provider "
                f"'{self._provider_id}'",
                code="model_not_supported",
            )
        if request.stream and not (self._config.supports_streaming and caps.supports_streaming):
            raise CapabilityUnsupportedError(
                f"Streaming is not enabled for custom provider '{self._provider_id}' "
                f"model '{request.model}'"
            )
        if request.tools and not (self._config.supports_tools and caps.supports_tools):
            raise CapabilityUnsupportedError(
                f"Tool calling is not enabled for custom provider '{self._provider_id}' "
                f"model '{request.model}'"
            )
        if request.response_format is not None and not (
            self._config.supports_structured_output and caps.supports_structured_output
        ):
            raise CapabilityUnsupportedError(
                f"Structured output (response_format) is not enabled for custom provider "
                f"'{self._provider_id}' model '{request.model}'"
            )
        if request.max_tokens > caps.max_output_tokens:
            raise CapabilityUnsupportedError(
                f"Requested max_tokens ({request.max_tokens}) exceeds configured ceiling "
                f"({caps.max_output_tokens}) for '{self._provider_id}:{request.model}'"
            )
        return caps

    def _resolve_pinned_endpoint(self) -> ValidatedEndpoint:
        return resolve_and_validate_custom_endpoint(
            self._config.base_url,
            policy=self._endpoint_policy,
            allow_insecure_http=self._config.allow_insecure_http,
            allow_private_network=self._config.allow_private_network,
            resolver_fn=self._resolver_fn,
        )

    def _build_headers(
        self,
        credentials: ResolvedCredential,
        endpoint: ValidatedEndpoint,
        *,
        accept_sse: bool = False,
    ) -> dict[str, str]:
        if self._config.requires_api_key and not credentials.api_key:
            raise ProviderError(
                f"API key is required for custom provider '{self._provider_id}' but missing",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_credentials_missing",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )

        headers: dict[str, str] = {
            "Host": endpoint.host_header,
            "Content-Type": "application/json",
            **self._attribution_headers,
            **self._validated_headers,
        }
        if accept_sse:
            headers["Accept"] = "text/event-stream"
        if credentials.api_key:
            headers["Authorization"] = f"Bearer {credentials.api_key}"
        return headers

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
            "max_tokens": request.max_tokens,
            "stream": stream,
        }
        if stream and self._config.supports_usage_reporting and caps.supports_stream_usage:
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
        return payload

    def _build_timeout(self, timeout_seconds: float) -> httpx.Timeout:
        effective = min(timeout_seconds, self._config.timeout_seconds)
        connect_timeout = min(5.0, effective / 2.0)
        return httpx.Timeout(
            connect=connect_timeout,
            read=effective,
            write=min(10.0, effective),
            pool=connect_timeout,
        )

    def _request_extensions(self, endpoint: ValidatedEndpoint) -> dict[str, Any]:
        if endpoint.scheme == "https":
            return {"sni_hostname": endpoint.original_host}
        return {}

    async def discover_models(
        self,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float = 15.0,
    ) -> list[str]:
        """Discover models from GET <base_url>/models when supported and enabled."""
        if not self._config.enabled:
            raise PolicyDeniedError(
                f"Custom provider '{self._provider_id}' is currently disabled",
                code="provider_disabled",
            )
        if not self._config.supports_model_discovery:
            raise CapabilityUnsupportedError(
                f"Model discovery is not supported for custom provider '{self._provider_id}'"
            )
        endpoint = self._resolve_pinned_endpoint()
        headers = self._build_headers(credentials, endpoint)
        pinned_url = endpoint.build_pinned_url("/models")

        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._build_timeout(timeout_seconds),
            follow_redirects=False,
        )
        try:
            response = await client.get(
                pinned_url,
                headers=headers,
                extensions=self._request_extensions(endpoint),
                timeout=self._build_timeout(timeout_seconds),
            )
        except Exception as exc:
            raise self.normalize_error(exc) from exc
        finally:
            if owns_client:
                await client.aclose()

        if 300 <= response.status_code < 400:
            raise PolicyDeniedError(
                f"Custom provider '{self._provider_id}' attempted a blocked HTTP redirect",
                code="ssrf_redirect_blocked",
            )
        if response.status_code >= 400:
            raise self._normalize_http_error(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                f"Custom provider '{self._provider_id}' /models returned malformed JSON",
                provider=self._provider_id,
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
        caps = self._validate_enabled_and_capabilities(request)
        endpoint = self._resolve_pinned_endpoint()
        headers = self._build_headers(credentials, endpoint)
        pinned_url = endpoint.build_pinned_url("/chat/completions")
        payload = self._build_payload(request, caps, stream=False)

        start = time.perf_counter()
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._build_timeout(timeout_seconds),
            follow_redirects=False,
        )
        try:
            response = await client.post(
                pinned_url,
                json=payload,
                headers=headers,
                extensions=self._request_extensions(endpoint),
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
                f"Custom provider '{self._provider_id}' attempted a blocked HTTP redirect",
                code="ssrf_redirect_blocked",
            )
        if response.status_code >= 400:
            raise self._normalize_http_error(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                f"Custom provider '{self._provider_id}' returned malformed JSON body",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="provider_malformed_response",
                upstream_status=response.status_code,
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
            provider=self._provider_id,
            model=str(data.get("model") or request.model),
            content=content,
            finish_reason=finish_reason,
            usage=self.normalize_usage(data),
            latency_ms=latency_ms,
            tool_calls=tool_calls,
            raw_provider_metadata={"custom_provider": self._provider_id},
        )

    async def stream(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> AsyncIterator[NormalizedStreamChunk]:
        caps = self._validate_enabled_and_capabilities(request)
        endpoint = self._resolve_pinned_endpoint()
        headers = self._build_headers(credentials, endpoint, accept_sse=True)
        pinned_url = endpoint.build_pinned_url("/chat/completions")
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
                pinned_url,
                json=payload,
                headers=headers,
                extensions=self._request_extensions(endpoint),
                timeout=self._build_timeout(timeout_seconds),
            ) as response:
                if 300 <= response.status_code < 400:
                    raise PolicyDeniedError(
                        f"Custom provider '{self._provider_id}' stream attempted an HTTP redirect, "
                        "which is blocked",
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
                            f"Custom provider '{self._provider_id}' returned malformed SSE JSON",
                            provider=self._provider_id,
                            category=ErrorCategory.PROVIDER_UNKNOWN,
                            code="provider_malformed_stream",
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
                                provider=self._provider_id,
                                model=request.model,
                                delta_content=delta_text if isinstance(delta_text, str) else "",
                                finish_reason=None,
                                usage=None,
                                is_final=False,
                                delta_tool_calls=delta_tc,
                            )

            yield NormalizedStreamChunk(
                id=chunk_id,
                provider=self._provider_id,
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
        return TokenUsage(
            prompt_tokens=prompt_raw,
            completion_tokens=completion_raw,
            total_tokens=total_tokens,
            raw_metadata={
                "prompt_tokens": prompt_raw,
                "completion_tokens": completion_raw,
                "total_tokens": total_tokens,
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
        if isinstance(error, (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout)):
            return ProviderError(
                f"Could not connect to custom provider '{self._provider_id}' before dispatch",
                provider=self._provider_id,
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
                f"Custom provider '{self._provider_id}' timed out after dispatch "
                "(outcome ambiguous)",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH,
                code="provider_read_timeout",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Unexpected error communicating with custom provider '{self._provider_id}' "
            f"({type(error).__name__})",
            provider=self._provider_id,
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
                f"Custom provider '{self._provider_id}' authentication failed",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_auth_failed",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code in (400, 404, 422):
            return ProviderError(
                f"Custom provider '{self._provider_id}' rejected request (HTTP {status_code})",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_INVALID_REQUEST,
                code="provider_invalid_request",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code == 429:
            return ProviderError(
                f"Custom provider '{self._provider_id}' rate limit exceeded",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_RATE_LIMIT,
                code="provider_rate_limited",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code == 503:
            return ProviderError(
                f"Custom provider '{self._provider_id}' temporarily unavailable",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                code="provider_unavailable",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code in (500, 502, 504):
            return ProviderError(
                f"Custom provider '{self._provider_id}' server error ({status_code})",
                provider=self._provider_id,
                category=ErrorCategory.PROVIDER_TRANSIENT,
                code="provider_server_error",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Custom provider '{self._provider_id}' returned unexpected status ({status_code})",
            provider=self._provider_id,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="provider_unexpected_status",
            upstream_status=status_code,
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=True,
        )


def _is_non_negative_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
