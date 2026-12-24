"""Native Anthropic provider adapter targeting the official Anthropic Messages API.

Official API reference (verified 2026-12-21):
- API Overview: https://platform.claude.com/docs/en/api/overview
- Versioning: https://platform.claude.com/docs/en/api/versioning
- Create Message: https://platform.claude.com/docs/en/api/messages/create
- Streaming: https://platform.claude.com/docs/en/build-with-claude/streaming
- Endpoint: POST https://api.anthropic.com/v1/messages
- Required Headers: ``x-api-key`` and ``anthropic-version`` (default ``2023-06-01``).

Translation notes:
Anthropic Messages API differs deliberately from OpenAI Chat Completions:
- ``system`` messages are extracted to the top-level ``system`` block list.
- Non-system messages must contain only ``user`` / ``assistant`` roles and start with ``user``.
- ``stop`` maps to ``stop_sequences``.
- Setting both ``temperature`` and ``top_p`` simultaneously is rejected explicitly.
- Streaming uses typed SSE events (``message_start``, ``content_block_delta``,
  ``message_delta``, ``message_stop``) splitting input/cache usage and output usage across events.
"""

from __future__ import annotations

import json
import re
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

ANTHROPIC_ALLOWED_HOSTS: frozenset[str] = frozenset({"api.anthropic.com"})
ANTHROPIC_BASE_URL = "https://api.anthropic.com/v1"
DEFAULT_ANTHROPIC_API_VERSION = "2023-06-01"
_VERSION_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BETA_HEADER_PATTERN = re.compile(r"^[A-Za-z0-9._,\-]{1,256}$")

DEFAULT_ANTHROPIC_MODELS: dict[str, ModelCapabilities] = {
    "claude-sonnet-4-20250514": ModelCapabilities(
        provider=ProviderId.ANTHROPIC.value,
        model_id="claude-sonnet-4-20250514",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_top_p=True,
        supports_stop=True,
        supports_structured_output=False,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        max_context_tokens=200_000,
        max_output_tokens=64_000,
    ),
    "claude-3-7-sonnet-20250219": ModelCapabilities(
        provider=ProviderId.ANTHROPIC.value,
        model_id="claude-3-7-sonnet-20250219",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_top_p=True,
        supports_stop=True,
        supports_structured_output=False,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        max_context_tokens=200_000,
        max_output_tokens=64_000,
    ),
    "claude-3-5-haiku-20241022": ModelCapabilities(
        provider=ProviderId.ANTHROPIC.value,
        model_id="claude-3-5-haiku-20241022",
        supports_streaming=True,
        supports_system_messages=True,
        supports_tools=True,
        supports_temperature=True,
        supports_top_p=True,
        supports_stop=True,
        supports_structured_output=False,
        supports_stream_usage=True,
        supports_usage_reporting=True,
        supports_model_discovery=True,
        max_context_tokens=200_000,
        max_output_tokens=8_192,
    ),
}

_STOP_REASON_MAP: dict[str, str] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}


class AnthropicAdapter:
    """Native async adapter translating normalized chat requests to Anthropic Messages API."""

    def __init__(
        self,
        *,
        base_url: str = ANTHROPIC_BASE_URL,
        api_version: str = DEFAULT_ANTHROPIC_API_VERSION,
        models: dict[str, ModelCapabilities] | None = None,
        http_client: httpx.AsyncClient | None = None,
        allowed_hosts: frozenset[str] = ANTHROPIC_ALLOWED_HOSTS,
    ) -> None:
        self._allowed_hosts = allowed_hosts
        validate_provider_url(base_url, allowed_hosts=self._allowed_hosts)
        if not _VERSION_PATTERN.match(api_version):
            raise ValidationError(
                f"Invalid Anthropic API version header format: '{api_version}'",
                code="invalid_anthropic_version",
            )
        self._base_url = base_url.rstrip("/")
        self._api_version = api_version
        self._models = dict(models) if models is not None else dict(DEFAULT_ANTHROPIC_MODELS)
        self._http_client = http_client

    @property
    def provider_id(self) -> str:
        return ProviderId.ANTHROPIC.value

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
        return self._models.get(model_id)

    def list_models(self) -> list[ModelCapabilities]:
        return list(self._models.values())

    def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(
            provider=ProviderId.ANTHROPIC.value,
            configured=bool(self._models),
            detail=(
                f"{len(self._models)} Anthropic models registered "
                f"(anthropic-version={self._api_version})"
            ),
            provider_type="builtin",
            enabled=True,
        )

    def _validate_capabilities(self, request: NormalizedChatRequest) -> ModelCapabilities:
        validate_gemini_model_id(request.model)
        caps = self.get_model_metadata(request.model)
        if caps is None:
            raise CapabilityUnsupportedError(
                f"Model '{request.model}' is not enabled on the Anthropic adapter",
                code="model_not_supported",
            )
        if request.stream and not caps.supports_streaming:
            raise CapabilityUnsupportedError(
                f"Streaming is not supported for Anthropic model '{request.model}'"
            )
        if request.tools and not caps.supports_tools:
            raise CapabilityUnsupportedError(
                f"Tool calling translation is not enabled for Anthropic model '{request.model}'"
            )
        if request.response_format is not None and not caps.supports_structured_output:
            raise CapabilityUnsupportedError(
                "Anthropic Messages API does not accept OpenAI-style response_format directly; "
                "failing explicitly rather than discarding request semantics"
            )
        if request.temperature is not None and request.top_p is not None:
            raise ValidationError(
                "Anthropic Messages API rejects specifying both temperature and top_p together",
                code="anthropic_conflicting_sampling_params",
            )
        if request.temperature is not None and request.temperature > 1.0:
            raise ValidationError(
                "Anthropic Messages API requires temperature to be between 0.0 and 1.0",
                code="anthropic_invalid_temperature",
            )
        if request.max_tokens > caps.max_output_tokens:
            raise CapabilityUnsupportedError(
                f"Requested max_tokens ({request.max_tokens}) exceeds Anthropic model "
                f"'{request.model}' limit ({caps.max_output_tokens})"
            )
        return caps

    def _translate_tools(self, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        translated: list[dict[str, Any]] = []
        for tool in tools:
            if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
                fn = tool["function"]
                name = fn.get("name")
                if not isinstance(name, str) or not name:
                    raise ValidationError("Tool definition missing function.name")
                entry: dict[str, Any] = {
                    "name": name,
                    "input_schema": fn.get("parameters")
                    if isinstance(fn.get("parameters"), dict)
                    else {"type": "object", "properties": {}},
                }
                if isinstance(fn.get("description"), str) and fn["description"]:
                    entry["description"] = fn["description"]
                translated.append(entry)
            elif isinstance(tool.get("name"), str) and isinstance(tool.get("input_schema"), dict):
                entry = {
                    "name": tool["name"],
                    "input_schema": tool["input_schema"],
                }
                if isinstance(tool.get("description"), str) and tool["description"]:
                    entry["description"] = tool["description"]
                translated.append(entry)
            else:
                raise CapabilityUnsupportedError(
                    "Unsupported tool definition format for Anthropic Messages API"
                )
        return translated

    def _translate_tool_choice(self, tool_choice: str | dict[str, Any]) -> dict[str, Any]:
        if isinstance(tool_choice, str):
            mapping = {"auto": "auto", "required": "any", "none": "none"}
            if tool_choice in mapping:
                return {"type": mapping[tool_choice]}
            raise ValidationError(f"Unsupported tool_choice value '{tool_choice}' for Anthropic")
        if isinstance(tool_choice, dict):
            if tool_choice.get("type") in ("auto", "any", "none"):
                return {"type": tool_choice["type"]}
            if tool_choice.get("type") == "tool" and isinstance(tool_choice.get("name"), str):
                return {"type": "tool", "name": tool_choice["name"]}
            if tool_choice.get("type") == "function" and isinstance(
                tool_choice.get("function"), dict
            ):
                fn_name = tool_choice["function"].get("name")
                if isinstance(fn_name, str) and fn_name:
                    return {"type": "tool", "name": fn_name}
        raise ValidationError("Unsupported tool_choice object for Anthropic Messages API")

    def _build_payload(self, request: NormalizedChatRequest, *, stream: bool) -> dict[str, Any]:
        system_blocks: list[dict[str, Any]] = []
        messages: list[dict[str, Any]] = []

        for msg in request.messages:
            if msg.role == "system":
                system_blocks.append({"type": "text", "text": msg.content})
            elif msg.role == "user":
                blocks: list[dict[str, Any]] = [{"type": "text", "text": msg.content}]
                if messages and messages[-1]["role"] == "user":
                    messages[-1]["content"].extend(blocks)
                else:
                    messages.append({"role": "user", "content": blocks})
            elif msg.role == "assistant":
                blocks = []
                if msg.content:
                    blocks.append({"type": "text", "text": msg.content})
                for tc in msg.tool_calls:
                    raw_fn = tc.get("function")
                    fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
                    raw_args = fn.get("arguments", "{}")
                    try:
                        parsed_input = json.loads(raw_args) if isinstance(raw_args, str) else {}
                    except ValueError as exc:
                        raise ValidationError(
                            "Assistant tool_calls arguments must be valid JSON for Anthropic"
                        ) from exc
                    if not isinstance(parsed_input, dict):
                        parsed_input = {"value": parsed_input}
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": str(tc.get("id") or f"toolu_{uuid4().hex[:16]}"),
                            "name": str(fn.get("name") or ""),
                            "input": parsed_input,
                        }
                    )
                if not blocks:
                    raise ValidationError("Assistant message must have text content or tool_calls")
                messages.append({"role": "assistant", "content": blocks})
            elif msg.role == "tool":
                if not msg.tool_call_id:
                    raise ValidationError(
                        "Tool result message requires tool_call_id for Anthropic Messages API"
                    )
                tool_block: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": msg.tool_call_id,
                    "content": msg.content,
                }
                if messages and messages[-1]["role"] == "user":
                    messages[-1]["content"].append(tool_block)
                else:
                    messages.append({"role": "user", "content": [tool_block]})
            else:
                raise CapabilityUnsupportedError(
                    f"Message role '{msg.role}' cannot be silently translated for Anthropic "
                    "Messages API"
                )

        if not messages:
            raise ValidationError(
                "Anthropic Messages API requires at least one non-system message",
                code="anthropic_missing_messages",
            )
        if messages[0]["role"] != "user":
            raise ValidationError(
                "Anthropic Messages API requires the first non-system message to have role 'user'",
                code="anthropic_first_message_not_user",
            )

        payload: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "messages": messages,
            "stream": stream,
        }
        if system_blocks:
            anthropic_ext = request.provider_extensions.get("anthropic")
            if isinstance(anthropic_ext, dict) and isinstance(
                anthropic_ext.get("system_cache_control"), dict
            ):
                system_blocks[-1]["cache_control"] = anthropic_ext["system_cache_control"]
            payload["system"] = system_blocks

        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.top_p is not None:
            payload["top_p"] = request.top_p
        if request.stop:
            payload["stop_sequences"] = list(request.stop)
        if request.tools:
            payload["tools"] = self._translate_tools(request.tools)
            if request.tool_choice is not None:
                payload["tool_choice"] = self._translate_tool_choice(request.tool_choice)

        anthropic_ext = request.provider_extensions.get("anthropic")
        if isinstance(anthropic_ext, dict):
            for allowed_key in ("top_k", "metadata", "thinking"):
                if allowed_key in anthropic_ext:
                    payload[allowed_key] = anthropic_ext[allowed_key]

        return payload

    def _build_headers(
        self,
        credentials: ResolvedCredential,
        request: NormalizedChatRequest | None = None,
    ) -> dict[str, str]:
        if not credentials.api_key:
            raise ProviderError(
                "Anthropic API key is missing from resolved credentials",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_credentials_missing",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        headers: dict[str, str] = {
            "x-api-key": credentials.api_key,
            "anthropic-version": self._api_version,
            "Content-Type": "application/json",
        }
        if request is not None:
            anthropic_ext = request.provider_extensions.get("anthropic")
            if isinstance(anthropic_ext, dict) and "beta" in anthropic_ext:
                beta_val = str(anthropic_ext["beta"]).strip()
                if not _BETA_HEADER_PATTERN.match(beta_val):
                    raise ValidationError(
                        "Invalid anthropic-beta extension header value",
                        code="invalid_header_value",
                    )
                headers["anthropic-beta"] = beta_val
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
        """Discover available Anthropic model IDs via GET /v1/models."""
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
                "Anthropic endpoint attempted an HTTP redirect, which is blocked",
                code="ssrf_redirect_blocked",
            )
        if response.status_code >= 400:
            raise self._normalize_http_error(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                "Anthropic /models returned malformed JSON",
                provider=ProviderId.ANTHROPIC.value,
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
        self._validate_capabilities(request)
        headers = self._build_headers(credentials, request)
        url = validate_provider_url(
            f"{self._base_url}/messages",
            allowed_hosts=self._allowed_hosts,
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

        if 300 <= response.status_code < 400:
            raise PolicyDeniedError(
                "Anthropic endpoint attempted an HTTP redirect, which is blocked",
                code="ssrf_redirect_blocked",
            )
        if response.status_code >= 400:
            raise self._normalize_http_error(response)

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                "Anthropic returned malformed JSON response body",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_UNKNOWN,
                code="provider_malformed_response",
                upstream_status=response.status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            ) from exc

        text, tool_calls, block_types = self._extract_content_blocks(data)
        raw_stop = data.get("stop_reason")
        finish_reason = (
            _STOP_REASON_MAP.get(str(raw_stop), "stop")
            if raw_stop
            else ("tool_calls" if tool_calls else "stop")
        )

        return NormalizedChatResponse(
            id=str(data.get("id") or f"msg_{uuid4().hex[:24]}"),
            provider=ProviderId.ANTHROPIC.value,
            model=str(data.get("model") or request.model),
            content=text,
            finish_reason=finish_reason,
            usage=self.normalize_usage(data),
            latency_ms=latency_ms,
            tool_calls=tool_calls,
            raw_provider_metadata={
                "anthropic_id": data.get("id"),
                "stop_reason": raw_stop,
                "content_block_types": block_types,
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
        headers = {**self._build_headers(credentials, request), "Accept": "text/event-stream"}
        url = validate_provider_url(
            f"{self._base_url}/messages",
            allowed_hosts=self._allowed_hosts,
        )
        payload = self._build_payload(request, stream=True)

        chunk_id = f"msg_{uuid4().hex[:24]}"
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._build_timeout(timeout_seconds),
            follow_redirects=False,
        )
        current_event: str | None = None
        received_any_event = False
        last_finish_reason: str | None = None

        # Anthropic splits streaming usage across message_start (input + cache) and
        # message_delta (output_tokens). Merge both before emitting final chunk.
        start_usage_raw: dict[str, Any] = {}
        delta_output_tokens: int | None = None
        block_index_to_tool_index: dict[int, int] = {}
        next_tool_index = 0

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
                        "Anthropic stream endpoint attempted an HTTP redirect, which is blocked",
                        code="ssrf_redirect_blocked",
                    )
                if response.status_code >= 400:
                    await response.aread()
                    raise self._normalize_http_error(response)

                async for line in response.aiter_lines():
                    stripped = line.strip()
                    if not stripped:
                        current_event = None
                        continue
                    if stripped.startswith("event:"):
                        current_event = stripped[6:].strip()
                        continue
                    if not stripped.startswith("data:"):
                        continue
                    raw_data = stripped[5:].strip()
                    if not raw_data:
                        continue

                    try:
                        event_data = json.loads(raw_data)
                    except ValueError as exc:
                        raise ProviderError(
                            "Anthropic stream returned malformed JSON event",
                            provider=ProviderId.ANTHROPIC.value,
                            category=ErrorCategory.PROVIDER_UNKNOWN,
                            code="provider_malformed_stream",
                            retryable=False,
                            fallback_eligible=False,
                            dispatch_confirmed=True,
                        ) from exc

                    received_any_event = True
                    evt_type = str(event_data.get("type") or current_event or "")

                    if evt_type == "ping":
                        continue
                    if evt_type == "error":
                        err_info = event_data.get("error")
                        err_type = (
                            err_info.get("type", "api_error")
                            if isinstance(err_info, dict)
                            else "api_error"
                        )
                        raise ProviderError(
                            f"Anthropic mid-stream error ({err_type})",
                            provider=ProviderId.ANTHROPIC.value,
                            category=ErrorCategory.PROVIDER_UNKNOWN,
                            code="anthropic_stream_error",
                            retryable=False,
                            fallback_eligible=False,
                            dispatch_confirmed=True,
                        )
                    if evt_type == "message_start":
                        msg_obj = event_data.get("message")
                        if isinstance(msg_obj, dict):
                            if isinstance(msg_obj.get("id"), str):
                                chunk_id = msg_obj["id"]
                            usage_obj = msg_obj.get("usage")
                            if isinstance(usage_obj, dict):
                                start_usage_raw = dict(usage_obj)
                    elif evt_type == "content_block_start":
                        cblock = event_data.get("content_block")
                        b_idx = event_data.get("index")
                        if (
                            isinstance(cblock, dict)
                            and cblock.get("type") == "tool_use"
                            and isinstance(b_idx, int)
                        ):
                            tool_idx = next_tool_index
                            next_tool_index += 1
                            block_index_to_tool_index[b_idx] = tool_idx
                            tool_id = str(cblock.get("id") or f"toolu_{tool_idx}")
                            tool_name = str(cblock.get("name") or "")
                            yield NormalizedStreamChunk(
                                id=chunk_id,
                                provider=ProviderId.ANTHROPIC.value,
                                model=request.model,
                                delta_content="",
                                finish_reason=None,
                                usage=None,
                                is_final=False,
                                delta_tool_calls=(
                                    {
                                        "index": tool_idx,
                                        "id": tool_id,
                                        "type": "function",
                                        "function": {"name": tool_name, "arguments": ""},
                                    },
                                ),
                            )
                    elif evt_type == "content_block_delta":
                        delta = event_data.get("delta")
                        if isinstance(delta, dict) and delta.get("type") == "text_delta":
                            text = delta.get("text")
                            if isinstance(text, str) and text:
                                yield NormalizedStreamChunk(
                                    id=chunk_id,
                                    provider=ProviderId.ANTHROPIC.value,
                                    model=request.model,
                                    delta_content=text,
                                    finish_reason=None,
                                    usage=None,
                                    is_final=False,
                                )
                        elif isinstance(delta, dict) and delta.get("type") == "input_json_delta":
                            partial = delta.get("partial_json")
                            b_idx = event_data.get("index")
                            if (
                                isinstance(partial, str)
                                and partial
                                and isinstance(b_idx, int)
                                and b_idx in block_index_to_tool_index
                            ):
                                yield NormalizedStreamChunk(
                                    id=chunk_id,
                                    provider=ProviderId.ANTHROPIC.value,
                                    model=request.model,
                                    delta_content="",
                                    finish_reason=None,
                                    usage=None,
                                    is_final=False,
                                    delta_tool_calls=(
                                        {
                                            "index": block_index_to_tool_index[b_idx],
                                            "function": {"arguments": partial},
                                        },
                                    ),
                                )
                    elif evt_type == "message_delta":
                        delta = event_data.get("delta")
                        if isinstance(delta, dict) and delta.get("stop_reason"):
                            last_finish_reason = _STOP_REASON_MAP.get(
                                str(delta["stop_reason"]), "stop"
                            )
                        usage_obj = event_data.get("usage")
                        if isinstance(usage_obj, dict):
                            out_val = usage_obj.get("output_tokens")
                            if _is_non_negative_int(out_val):
                                delta_output_tokens = out_val
                    elif evt_type == "message_stop":
                        break

            merged_usage_dict = dict(start_usage_raw)
            if delta_output_tokens is not None:
                merged_usage_dict["output_tokens"] = delta_output_tokens
            final_usage = (
                self.normalize_usage({"usage": merged_usage_dict}) if merged_usage_dict else None
            )
            if final_usage is not None and not final_usage.is_complete:
                final_usage = None

            yield NormalizedStreamChunk(
                id=chunk_id,
                provider=ProviderId.ANTHROPIC.value,
                model=request.model,
                delta_content="",
                finish_reason=last_finish_reason or "stop",
                usage=final_usage,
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
        """Extract Anthropic input/output tokens plus cache creation/read token metadata."""
        usage = raw_payload.get("usage")
        if not isinstance(usage, dict):
            return TokenUsage(prompt_tokens=None, completion_tokens=None, total_tokens=None)

        input_raw = usage.get("input_tokens")
        output_raw = usage.get("output_tokens")
        if not _is_non_negative_int(input_raw) or not _is_non_negative_int(output_raw):
            return TokenUsage(
                prompt_tokens=None,
                completion_tokens=None,
                total_tokens=None,
                raw_metadata={"malformed": True},
            )

        cache_create_raw = usage.get("cache_creation_input_tokens")
        cache_read_raw = usage.get("cache_read_input_tokens")
        cache_creation = cache_create_raw if _is_non_negative_int(cache_create_raw) else None
        cache_read = cache_read_raw if _is_non_negative_int(cache_read_raw) else None

        # Conservative total input accounting: include cache creation + read tokens so
        # cached/written prompt tokens are never omitted from gateway spend ceilings.
        total_prompt = input_raw + (cache_creation or 0) + (cache_read or 0)
        total_tokens = total_prompt + output_raw

        raw_meta: dict[str, Any] = {
            "input_tokens": input_raw,
            "output_tokens": output_raw,
        }
        if cache_creation is not None:
            raw_meta["cache_creation_input_tokens"] = cache_creation
        if cache_read is not None:
            raw_meta["cache_read_input_tokens"] = cache_read

        return TokenUsage(
            prompt_tokens=total_prompt,
            completion_tokens=output_raw,
            total_tokens=total_tokens,
            cache_creation_input_tokens=cache_creation,
            cache_read_input_tokens=cache_read,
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
                "Could not connect to Anthropic API before request dispatch",
                provider=ProviderId.ANTHROPIC.value,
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
                "Anthropic API timed out or disconnected after dispatch; outcome is ambiguous",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_TIMEOUT_POST_DISPATCH,
                code="provider_read_timeout",
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Unexpected Anthropic transport error ({type(error).__name__})",
            provider=ProviderId.ANTHROPIC.value,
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
                "Anthropic authentication or permission error",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_AUTH,
                code="provider_auth_failed",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code in (400, 404, 413, 422):
            return ProviderError(
                f"Anthropic rejected request as invalid (HTTP {status_code})",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_INVALID_REQUEST,
                code="provider_invalid_request",
                upstream_status=status_code,
                retryable=False,
                fallback_eligible=False,
                dispatch_confirmed=False,
            )
        if status_code == 429:
            return ProviderError(
                "Anthropic upstream rate limit exceeded",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_RATE_LIMIT,
                code="provider_rate_limited",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        # Anthropic returns HTTP 529 overloaded_error for transient capacity spikes
        if status_code in (503, 529):
            return ProviderError(
                f"Anthropic upstream overloaded or unavailable (HTTP {status_code})",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_UNAVAILABLE,
                code="provider_unavailable",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=False,
            )
        if status_code in (500, 502, 504):
            return ProviderError(
                f"Anthropic upstream transient server error ({status_code})",
                provider=ProviderId.ANTHROPIC.value,
                category=ErrorCategory.PROVIDER_TRANSIENT,
                code="provider_server_error",
                upstream_status=status_code,
                retryable=True,
                fallback_eligible=True,
                dispatch_confirmed=True,
            )
        return ProviderError(
            f"Anthropic returned unexpected status ({status_code})",
            provider=ProviderId.ANTHROPIC.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            code="provider_unexpected_status",
            upstream_status=status_code,
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=True,
        )

    @staticmethod
    def _extract_content_blocks(
        data: dict[str, Any],
    ) -> tuple[str, tuple[dict[str, Any], ...], list[str]]:
        blocks = data.get("content")
        if not isinstance(blocks, list):
            return "", (), []
        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        block_types: list[str] = []
        for idx, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "unknown")
            block_types.append(btype)
            if btype == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
            elif btype == "tool_use":
                name = block.get("name")
                if isinstance(name, str) and name:
                    raw_input = block.get("input")
                    args_str = json.dumps(
                        raw_input if isinstance(raw_input, dict) else {},
                        separators=(",", ":"),
                    )
                    tool_calls.append(
                        {
                            "id": str(block.get("id") or f"toolu_{idx}"),
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": args_str,
                            },
                        }
                    )
        return "".join(texts), tuple(tool_calls), block_types


def _is_non_negative_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
