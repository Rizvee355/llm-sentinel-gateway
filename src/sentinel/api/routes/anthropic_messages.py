"""Anthropic Messages API compatible ingress endpoint (POST /v1/messages).

Translates Anthropic Messages requests into Sentinel's normalized request pipeline so every
call passes through identical authentication, rate limiting, deterministic routing, versioned
pricing, atomic SQLite BEGIN IMMEDIATE micro-USD budget reservations, audit logging, and
secret/prompt redaction.

Supported:
- ``x-api-key: sgw_...`` or ``Authorization: Bearer sgw_...`` client authentication
- ``system`` (string or text block array), ``messages`` (text, ``tool_use``, ``tool_result``)
- ``tools`` and ``tool_choice`` translation across tool-capable providers
- Synchronous JSON responses and typed Anthropic SSE streaming (``message_start``,
  ``content_block_start``, ``content_block_delta``, ``content_block_stop``,
  ``message_delta``, ``message_stop``) with disconnect ``unknown_outcome`` accounting

Explicitly rejected (never silently dropped):
- Multimodal content blocks (``image``, ``document``, etc.)
"""

from __future__ import annotations

import json
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from sentinel.api.dependencies import get_request_id, require_anthropic_client_scope
from sentinel.core.exceptions import CapabilityUnsupportedError, ValidationError
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.modules.auth import AuthenticatedPrincipal

router = APIRouter(prefix="/v1", tags=["inference-anthropic"])

_FINISH_TO_ANTHROPIC_STOP_REASON: dict[str, str] = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "content_filter": "refusal",
}


class AnthropicMessageInput(BaseModel):
    role: Literal["user", "assistant"]
    content: str | list[dict[str, Any]]


class AnthropicMessagesRequest(BaseModel):
    model: str = Field(min_length=1, max_length=128)
    max_tokens: int = Field(ge=1)
    messages: list[AnthropicMessageInput] = Field(min_length=1, max_length=256)
    system: str | list[dict[str, Any]] | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    top_k: int | None = Field(default=None, ge=1)
    stop_sequences: list[str] | None = None
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    tool_choice: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None


def _extract_system_messages(system: str | list[dict[str, Any]] | None) -> list[ChatMessage]:
    if system is None:
        return []
    if isinstance(system, str):
        return [ChatMessage(role="system", content=system)] if system else []
    parts: list[str] = []
    for block in system:
        if not isinstance(block, dict):
            raise ValidationError("Each system block must be a JSON object")
        btype = block.get("type")
        if btype == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        else:
            raise CapabilityUnsupportedError(
                f"Unsupported system content block type '{btype}' on /v1/messages",
                code="unsupported_content_block",
            )
    joined = "\n".join(p for p in parts if p)
    return [ChatMessage(role="system", content=joined)] if joined else []


def _extract_tool_result_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                raise ValidationError("tool_result content list items must be JSON objects")
            itype = item.get("type")
            if itype == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            else:
                raise CapabilityUnsupportedError(
                    f"Multimodal or non-text tool_result block '{itype}' is not supported",
                    code="multimodal_unsupported",
                )
        return "".join(parts)
    raise ValidationError("tool_result content must be a string or list of text blocks")


def _translate_anthropic_messages(
    system: str | list[dict[str, Any]] | None,
    messages: list[AnthropicMessageInput],
) -> tuple[ChatMessage, ...]:
    normalized: list[ChatMessage] = _extract_system_messages(system)

    for msg in messages:
        if isinstance(msg.content, str):
            if not msg.content:
                raise ValidationError(f"Message with role '{msg.role}' cannot be empty")
            normalized.append(ChatMessage(role=msg.role, content=msg.content))
            continue

        if msg.role == "user":
            text_parts: list[str] = []
            tool_results: list[ChatMessage] = []
            for block in msg.content:
                if not isinstance(block, dict):
                    raise ValidationError("Each content block must be a JSON object")
                btype = block.get("type")
                if btype == "text" and isinstance(block.get("text"), str):
                    text_parts.append(block["text"])
                elif btype == "tool_result":
                    tool_use_id = block.get("tool_use_id")
                    if not isinstance(tool_use_id, str) or not tool_use_id:
                        raise ValidationError("tool_result block requires non-empty tool_use_id")
                    tool_results.append(
                        ChatMessage(
                            role="tool",
                            content=_extract_tool_result_text(block.get("content")),
                            tool_call_id=tool_use_id,
                        )
                    )
                else:
                    raise CapabilityUnsupportedError(
                        f"Multimodal or unsupported content block '{btype}' is not supported on "
                        "/v1/messages; text, tool_use, and tool_result blocks only",
                        code="multimodal_unsupported",
                    )
            if not text_parts and not tool_results:
                raise ValidationError("User message must contain at least one valid content block")
            normalized.extend(tool_results)
            if text_parts:
                normalized.append(ChatMessage(role="user", content="".join(text_parts)))
        else:
            text_parts = []
            tool_calls: list[dict[str, Any]] = []
            for idx, block in enumerate(msg.content):
                if not isinstance(block, dict):
                    raise ValidationError("Each content block must be a JSON object")
                btype = block.get("type")
                if btype == "text" and isinstance(block.get("text"), str):
                    text_parts.append(block["text"])
                elif btype == "tool_use":
                    name = block.get("name")
                    if not isinstance(name, str) or not name:
                        raise ValidationError("tool_use block requires non-empty name")
                    raw_input = block.get("input")
                    if raw_input is not None and not isinstance(raw_input, dict):
                        raise ValidationError("tool_use block input must be a JSON object")
                    tool_calls.append(
                        {
                            "id": str(block.get("id") or f"toolu_{idx}"),
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(
                                    raw_input if isinstance(raw_input, dict) else {},
                                    separators=(",", ":"),
                                ),
                            },
                        }
                    )
                else:
                    raise CapabilityUnsupportedError(
                        f"Unsupported assistant content block '{btype}' on /v1/messages",
                        code="unsupported_content_block",
                    )
            if not text_parts and not tool_calls:
                raise ValidationError("Assistant message must contain text or tool_use blocks")
            normalized.append(
                ChatMessage(
                    role="assistant",
                    content="".join(text_parts),
                    tool_calls=tuple(tool_calls),
                )
            )

    return tuple(normalized)


def _translate_anthropic_tools_to_openai(
    tools: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    converted: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            raise ValidationError("Each tool definition must be a JSON object")
        name = tool.get("name")
        schema = tool.get("input_schema")
        if not isinstance(name, str) or not name or not isinstance(schema, dict):
            raise CapabilityUnsupportedError(
                "Anthropic /v1/messages tools must be standard custom tools with 'name' and "
                "'input_schema' (server-side built-in tool types are not supported)",
                code="unsupported_tool_definition",
            )
        fn: dict[str, Any] = {"name": name, "parameters": schema}
        if isinstance(tool.get("description"), str) and tool["description"]:
            fn["description"] = tool["description"]
        converted.append({"type": "function", "function": fn})
    return converted


def _translate_anthropic_tool_choice_to_openai(
    tool_choice: dict[str, Any] | None,
) -> str | dict[str, Any] | None:
    if tool_choice is None:
        return None
    ctype = tool_choice.get("type")
    if ctype == "auto":
        return "auto"
    if ctype == "any":
        return "required"
    if ctype == "none":
        return "none"
    if ctype == "tool" and isinstance(tool_choice.get("name"), str) and tool_choice["name"]:
        return {"type": "function", "function": {"name": tool_choice["name"]}}
    raise ValidationError(f"Unsupported Anthropic tool_choice type '{ctype}'")


@router.post("/messages")
async def create_anthropic_message(
    payload: AnthropicMessagesRequest,
    request: Request,
    anthropic_version: str | None = Header(default=None, alias="anthropic-version"),
    principal: AuthenticatedPrincipal = Depends(require_anthropic_client_scope("inference:chat")),
) -> Response:
    """Anthropic Messages API compatible endpoint backed by Sentinel's core orchestrator."""
    _ = anthropic_version  # Accepted for official Anthropic SDK compatibility
    settings = request.app.state.settings
    if payload.max_tokens > settings.max_output_tokens_ceiling:
        raise ValidationError(
            f"Requested max_tokens ({payload.max_tokens}) exceeds gateway ceiling "
            f"({settings.max_output_tokens_ceiling})",
            code="max_tokens_exceeded",
        )

    normalized_messages = _translate_anthropic_messages(payload.system, payload.messages)
    openai_tools = _translate_anthropic_tools_to_openai(payload.tools)
    openai_tool_choice = _translate_anthropic_tool_choice_to_openai(payload.tool_choice)

    provider_extensions: dict[str, Any] = {}
    anthropic_ext: dict[str, Any] = {}
    if payload.top_k is not None:
        anthropic_ext["top_k"] = payload.top_k
    if payload.metadata is not None:
        anthropic_ext["metadata"] = payload.metadata
    if anthropic_ext:
        provider_extensions["anthropic"] = anthropic_ext

    normalized_req = NormalizedChatRequest(
        model=payload.model,
        messages=normalized_messages,
        max_tokens=payload.max_tokens,
        temperature=payload.temperature,
        top_p=payload.top_p,
        stop=tuple((payload.stop_sequences or ())[:8]),
        stream=payload.stream,
        tools=openai_tools,
        tool_choice=openai_tool_choice,
        provider_extensions=provider_extensions,
    )

    req_id = get_request_id(request) or f"req_{int(time.time() * 1000)}"
    orchestrator = request.app.state.orchestrator

    if normalized_req.stream:
        active_stream = await orchestrator.prepare_chat_stream(
            request_id=req_id,
            principal=principal,
            request=normalized_req,
        )
        return StreamingResponse(
            active_stream.iter_anthropic_sse_events(is_disconnected=request.is_disconnected),
            media_type="text/event-stream",
            headers=active_stream.response_headers(),
        )

    result = await orchestrator.execute_chat_completion(
        request_id=req_id,
        principal=principal,
        request=normalized_req,
    )
    resp = result.response

    content_blocks: list[dict[str, Any]] = []
    if resp.content:
        content_blocks.append({"type": "text", "text": resp.content})
    for tc in resp.tool_calls:
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        raw_args = fn.get("arguments", "{}")
        try:
            parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else {}
        except ValueError:
            parsed_args = {}
        if not isinstance(parsed_args, dict):
            parsed_args = {"value": parsed_args}
        content_blocks.append(
            {
                "type": "tool_use",
                "id": str(tc.get("id") or "toolu_0"),
                "name": str(fn.get("name") or ""),
                "input": parsed_args,
            }
        )

    usage_obj: dict[str, Any] = {
        "input_tokens": resp.usage.prompt_tokens or 0,
        "output_tokens": resp.usage.completion_tokens or 0,
    }
    if resp.usage.cache_creation_input_tokens is not None:
        usage_obj["cache_creation_input_tokens"] = resp.usage.cache_creation_input_tokens
    if resp.usage.cache_read_input_tokens is not None:
        usage_obj["cache_read_input_tokens"] = resp.usage.cache_read_input_tokens

    msg_id = resp.id if resp.id.startswith("msg_") else f"msg_{resp.id.replace('chatcmpl-', '')}"
    stop_reason = _FINISH_TO_ANTHROPIC_STOP_REASON.get(resp.finish_reason, "end_turn")
    provider_str = str(resp.provider)

    body: dict[str, Any] = {
        "id": msg_id,
        "type": "message",
        "role": "assistant",
        "model": resp.model,
        "content": content_blocks,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage_obj,
        "sentinel": {
            "provider": provider_str,
            "reservation_id": result.reservation_id,
            "pricing_version_id": result.pricing_version_id,
            "reconciled_cost_micro_usd": result.reconciled_cost_micro_usd,
            "billing_certainty": result.billing_certainty,
            "fallback_used": result.routing_trace.get("fallback_used", False),
        },
    }

    headers = {
        **result.rate_limit_headers.to_http_headers(),
        "X-Sentinel-Provider": provider_str,
        "X-Sentinel-Model": resp.model,
        "X-Sentinel-Reservation-ID": result.reservation_id,
    }
    return JSONResponse(status_code=200, content=body, headers=headers)
