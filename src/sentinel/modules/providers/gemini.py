"""Google Gemini provider adapter targeting the official Gemini Developer API (v1beta).

Official API reference (verified 2026-12-21):
- https://aistudio.google.com/api-reference/generate-content/generate-content
- https://aistudio.google.com/api-reference/generate-content/stream-generate-content
- Endpoint: https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
- Auth: ``x-goog-api-key`` request header (never placed in URL query string).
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
from sentinel.modules.providers.security import validate_gemini_model_id, validate_provider_url

GEMINI_ALLOWED_HOSTS: frozenset[str] = frozenset({"generativelanguage.googleapis.com"})
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

DEFAULT_GEMINI_MODELS: dict[str, ModelCapabilities] = {
    "gemini-2.5-flash": ModelCapabilities(
        provider=ProviderId.GEMINI,
        model_id="gemini-2.5-flash",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=1_048_576,
        max_output_tokens=65_536,
    ),
    "gemini-2.5-pro": ModelCapabilities(
        provider=ProviderId.GEMINI,
        model_id="gemini-2.5-pro",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=1_048_576,
        max_output_tokens=65_536,
    ),
    "gemini-2.0-flash": ModelCapabilities(
        provider=ProviderId.GEMINI,
        model_id="gemini-2.0-flash",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=False,
        supports_temperature=True,
        supports_stream_usage=True,
        max_context_tokens=1_048_576,
        max_output_tokens=8_192,
    ),
}

_FINISH_REASON_MAP: dict[str, str] = {
    "STOP": "stop",
    "MAX_TOKENS": "length",
    "SAFETY": "content_filter",
    "RECITATION": "content_filter",
    "OTHER": "stop",
}


class GeminiAdapter:
    """Async adapter for Google Gemini Developer API using allowlisted HTTPS endpoints."""

    def __init__(
        self,
        *,
        base_url: str = GEMINI_BASE_URL,
        models: dict[str, ModelCapabilities] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        validate_provider_url(base_url, allowed_hosts=GEMINI_ALLOWED_HOSTS)
        self._base_url = base_url.rstrip("/")
        self._models = dict(models) if models is not None else dict(DEFAULT_GEMINI_MODELS)
        self._http_client = http_client

    @property
    def provider_id(self) -> ProviderId:
        return ProviderId.GEMINI

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
        return self._models.get(model_id)

    def list_models(self) -> list[ModelCapabilities]:
        return list(self._models.values())

    def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(
            provider=ProviderId.GEMINI,
            configured=bool(self._models),
            detail=f"{len(self._models)} Gemini models registered",
        )

    def _validate_capabilities(self, request: NormalizedChatRequest) -> ModelCapabilities:
        validate_gemini_model_id(request.model)
        caps = self.get_model_metadata(request.model)
        if caps is None:
            raise CapabilityUnsupportedError(
                f"Model '{request.model}' is not enabled on the Gemini adapter",
                code="model_not_supported",
            )
        if request.stream and not caps.supports_streaming:
            raise CapabilityUnsupportedError(
                f"Streaming is not supported for Gemini model '{request.model}'"
            )
        if request.tools and not caps.supports_tools:
            raise CapabilityUnsupportedError(
                f"Tool calling is not yet supported for Gemini model '{request.model}' in v0.1.0"
            )
        if request.max_tokens > caps.max_output_tokens:
            raise CapabilityUnsupportedError(
                f"Requested max_tokens ({request.max_tokens}) exceeds Gemini model "
                f"'{request.model}' output limit ({caps.max_output_tokens})"
            )
        return caps

    def _build_payload(self, request: NormalizedChatRequest) -> dict[str, Any]:
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []

        for msg in request.messages:
            if msg.role == "system":
                system_parts.append({"text": msg.content})
            elif msg.role == "user":
                contents.append({"role": "user", "parts": [{"text": msg.content}]})
            elif msg.role == "assistant":
                contents.append({"role": "model", "parts": [{"text": msg.content}]})
            else:
                raise CapabilityUnsupportedError(
                    f"Message role '{msg.role}' is not supported by the Gemini adapter"
                )

        if not contents:
            raise CapabilityUnsupportedError(
                "Gemini requests must include at least one non-system message"
            )

        gen_config: dict[str, Any] = {"maxOutputTokens": request.max_tokens}
        if request.temperature is not None:
            gen_config["temperature"] = request.temperature
        if request.top_p is not None:
            gen_config["topP"] = request.top_p
        if request.stop:
            gen_config["stopSequences"] = list(request.stop)

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_config,
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        # Documented extension mechanism (e.g. safetySettings, thinkingConfig)
        gemini_ext = request.provider_extensions.get("gemini")
        if isinstance(gemini_ext, dict):
            for key in ("safetySettings", "thinkingConfig"):
                if key in gemini_ext:
                    if key == "thinkingConfig":
                        gen_config["thinkingConfig"] = gemini_ext[key]
                    else:
                        payload[key] = gemini_ext[key]

        return payload

    def _require_api_key(self, credentials: ResolvedCredential) -> str:
        if not credentials.api_key:
            raise ProviderError(
                "Gemini API key is missing from resolved credentials",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_credentials_missing",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        return credentials.api_key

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
        api_key = self._require_api_key(credentials)
        url = validate_provider_url(
            f"{self._base_url}/models/{request.model}:generateContent",
            allowed_hosts=GEMINI_ALLOWED_HOSTS,
        )
        payload = self._build_payload(request)
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }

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
                "Gemini returned malformed JSON response body",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="provider_malformed_response",
                upstream_status=response.status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            ) from exc

        text, finish_reason = self._extract_candidate_text(data)
        usage = self.normalize_usage(data)

        return NormalizedChatResponse(
            id=f"chatcmpl-{uuid4().hex[:24]}",
            provider=ProviderId.GEMINI,
            model=request.model,
            content=text,
            finish_reason=finish_reason,
            usage=usage,
            latency_ms=latency_ms,
            raw_provider_metadata={
                "modelVersion": data.get("modelVersion"),
                "responseId": data.get("responseId"),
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
        api_key = self._require_api_key(credentials)
        url = validate_provider_url(
            f"{self._base_url}/models/{request.model}:streamGenerateContent?alt=sse",
            allowed_hosts=GEMINI_ALLOWED_HOSTS,
        )
        payload = self._build_payload(request)
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "x-goog-api-key": api_key,
        }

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
                    if not stripped or not stripped.startswith("data:"):
                        continue
                    raw_data = stripped[5:].strip()
                    if not raw_data or raw_data == "[DONE]":
                        continue
                    try:
                        event_data = json.loads(raw_data)
                    except ValueError as exc:
                        raise ProviderError(
                            "Gemini stream returned malformed JSON event",
                            provider=ProviderId.GEMINI.value,
                            category=ErrorCategory.PROVIDER_UNKNOWN,
                            code="provider_malformed_stream",
                            retryable=False,
                            fallback_eligible=False,
                            dispatch_confirmed=True,
                        ) from exc

                    received_any_event = True
                    delta_text, finish = self._extract_candidate_text(event_data, allow_empty=True)
                    usage = self.normalize_usage(event_data)
                    if usage.is_complete:
                        last_usage = usage
                    if finish:
                        last_finish_reason = finish

                    if delta_text:
                        yield NormalizedStreamChunk(
                            id=chunk_id,
                            provider=ProviderId.GEMINI,
                            model=request.model,
                            delta_content=delta_text,
                            finish_reason=None,
                            usage=None,
                            is_final=False,
                        )

            yield NormalizedStreamChunk(
                id=chunk_id,
                provider=ProviderId.GEMINI,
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
        """Extract Gemini usageMetadata without ever coercing missing/invalid values to 0."""
        meta = raw_payload.get("usageMetadata")
        if not isinstance(meta, dict):
            return TokenUsage(prompt_tokens=None, completion_tokens=None, total_tokens=None)

        prompt_raw = meta.get("promptTokenCount")
        candidates_raw = meta.get("candidatesTokenCount")
        thoughts_raw = meta.get("thoughtsTokenCount", 0)
        total_raw = meta.get("totalTokenCount")

        if not _is_non_negative_int(prompt_raw) or not _is_non_negative_int(candidates_raw):
            return TokenUsage(
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                raw_metadata={"malformed": True},
            )

        thoughts_tokens = thoughts_raw if _is_non_negative_int(thoughts_raw) else 0
        completion_tokens = candidates_raw + thoughts_tokens
        total_tokens = (
            total_raw if _is_non_negative_int(total_raw) else prompt_raw + completion_tokens
        )

        return TokenUsage(
            prompt_tokens=prompt_raw,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            raw_metadata={
                "promptTokenCount": prompt_raw,
                "candidatesTokenCount": candidates_raw,
                "thoughtsTokenCount": thoughts_tokens,
                "totalTokenCount": total_tokens,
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
                "Could not connect to Gemini API before request dispatch",
                provider=ProviderId.GEMINI.value,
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
                "Gemini API timed out or disconnected after request dispatch; outcome is ambiguous",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH,
                code="provider_read_timeout",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Unexpected Gemini transport error ({type(error).__name__})",
            provider=ProviderId.GEMINI.value,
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
                "Gemini authentication or permission error",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_auth_failed",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code in (400, 404, 422):
            return ProviderError(
                "Gemini rejected request as invalid",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_INVALID_REQUEST,
                code="provider_invalid_request",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code == 429:
            return ProviderError(
                "Gemini upstream rate limit exceeded",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_RATE_LIMIT,
                code="provider_rate_limited",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code == 503:
            return ProviderError(
                "Gemini upstream service temporarily unavailable",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                code="provider_unavailable",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code in (500, 502, 504):
            return ProviderError(
                f"Gemini upstream returned transient server error ({status_code})",
                provider=ProviderId.GEMINI.value,
                category=ErrorCategory.PROVIDER_TRANSIENT,
                code="provider_server_error",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Gemini upstream returned unexpected status ({status_code})",
            provider=ProviderId.GEMINI.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="provider_unexpected_status",
            upstream_status=status_code,
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=True,
        )

    @staticmethod
    def _extract_candidate_text(
        data: dict[str, Any],
        *,
        allow_empty: bool = False,
    ) -> tuple[str, str]:
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            if allow_empty:
                return "", ""
            return "", "stop"
        first = candidates[0] if isinstance(candidates[0], dict) else {}
        content = first.get("content") or {}
        parts = content.get("parts") or []
        texts: list[str] = []
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    # Skip Gemini thought summary parts from visible output text if marked
                    if part.get("thought") is True:
                        continue
                    texts.append(part["text"])
        raw_finish = first.get("finishReason")
        finish_reason = (
            _FINISH_REASON_MAP.get(str(raw_finish), "stop")
            if raw_finish is not None
            else ("" if allow_empty else "stop")
        )
        return "".join(texts), finish_reason


def _is_non_negative_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
