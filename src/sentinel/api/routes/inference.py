"""OpenAI-compatible public inference API endpoints (/v1/models, /v1/chat/completions)."""

from __future__ import annotations

import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from sentinel.api.dependencies import get_request_id, require_client_scope
from sentinel.core.exceptions import CapabilityUnsupportedError, ValidationError
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.modules.auth import AuthenticatedPrincipal

router = APIRouter(prefix="/v1", tags=["inference"])


class OpenAIMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    name: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ChatCompletionRequest(BaseModel):
    model: str = Field(min_length=1, max_length=128)
    messages: list[OpenAIMessage] = Field(min_length=1, max_length=256)
    max_tokens: int | None = Field(default=None, ge=1)
    max_completion_tokens: int | None = Field(default=None, ge=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    stop: str | list[str] | None = None
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    response_format: dict[str, Any] | None = None
    provider_extensions: dict[str, Any] = Field(default_factory=dict)


def _normalize_openai_message(msg: OpenAIMessage) -> ChatMessage:
    """Normalize an OpenAI message; flatten text arrays and reject multimodal blocks."""
    text_content = ""
    if isinstance(msg.content, str):
        text_content = msg.content
    elif isinstance(msg.content, list):
        parts: list[str] = []
        for block in msg.content:
            if not isinstance(block, dict):
                raise ValidationError("Each message content block must be a JSON object")
            btype = block.get("type")
            if btype == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
            else:
                raise CapabilityUnsupportedError(
                    f"Multimodal or non-text content block '{btype}' is not supported; "
                    "only text content blocks are supported",
                    code="multimodal_unsupported",
                )
        text_content = "".join(parts)
    elif msg.content is None:
        text_content = ""

    tool_calls = tuple(msg.tool_calls or ())
    if msg.role == "tool":
        if not msg.tool_call_id:
            raise ValidationError("Messages with role 'tool' must specify 'tool_call_id'")
    elif msg.role == "assistant":
        if not text_content and not tool_calls:
            raise ValidationError("Assistant message must contain non-empty content or tool_calls")
    elif not text_content:
        raise ValidationError(f"Message with role '{msg.role}' must contain non-empty text content")

    return ChatMessage(
        role=msg.role,
        content=text_content,
        name=msg.name,
        tool_call_id=msg.tool_call_id,
        tool_calls=tool_calls,
    )


@router.get("/models")
async def list_models(
    request: Request,
    principal: AuthenticatedPrincipal = Depends(require_client_scope("models:read")),
) -> dict[str, Any]:
    """OpenAI-compatible model catalog exposing registered models and active routing aliases."""
    registry = request.app.state.provider_registry
    routing = request.app.state.routing_service
    now_ts = int(time.time())

    data: list[dict[str, Any]] = []
    seen: set[str] = set()

    for caps in registry.list_models():
        provider_str = str(caps.provider)
        qualified = f"{provider_str}:{caps.model_id}"
        if not (principal.is_model_allowed(caps.model_id) or principal.is_model_allowed(qualified)):
            continue
        if caps.model_id not in seen:
            seen.add(caps.model_id)
            data.append(
                {
                    "id": caps.model_id,
                    "object": "model",
                    "created": now_ts,
                    "owned_by": provider_str,
                    "sentinel_capabilities": {
                        "provider": provider_str,
                        "supports_streaming": caps.supports_streaming,
                        "supports_tools": caps.supports_tools,
                        "supports_structured_output": caps.supports_structured_output,
                        "supports_usage_reporting": caps.supports_usage_reporting,
                        "supports_model_discovery": caps.supports_model_discovery,
                        "max_context_tokens": caps.max_context_tokens,
                        "max_output_tokens": caps.max_output_tokens,
                    },
                }
            )

    for policy in routing.list_policies(active_only=True):
        if policy.alias not in seen and principal.is_model_allowed(policy.alias):
            seen.add(policy.alias)
            data.append(
                {
                    "id": policy.alias,
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "sentinel-routing-policy",
                }
            )

    return {"object": "list", "data": data}


@router.post("/chat/completions")
async def create_chat_completion(
    payload: ChatCompletionRequest,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(require_client_scope("inference:chat")),
) -> Response:
    """OpenAI-compatible chat completions endpoint with deterministic routing and budget control."""
    settings = request.app.state.settings
    requested_max_tokens = (
        payload.max_completion_tokens
        if payload.max_completion_tokens is not None
        else payload.max_tokens
    )
    if requested_max_tokens is None:
        effective_max_tokens = settings.default_max_output_tokens
    elif requested_max_tokens > settings.max_output_tokens_ceiling:
        raise ValidationError(
            f"Requested max_tokens ({requested_max_tokens}) exceeds gateway ceiling "
            f"({settings.max_output_tokens_ceiling})",
            code="max_tokens_exceeded",
        )
    else:
        effective_max_tokens = requested_max_tokens

    stop_tuple: tuple[str, ...]
    if payload.stop is None:
        stop_tuple = ()
    elif isinstance(payload.stop, str):
        stop_tuple = (payload.stop,)
    else:
        stop_tuple = tuple(payload.stop[:8])

    normalized_messages = tuple(_normalize_openai_message(m) for m in payload.messages)

    normalized_req = NormalizedChatRequest(
        model=payload.model,
        messages=normalized_messages,
        max_tokens=effective_max_tokens,
        temperature=payload.temperature,
        top_p=payload.top_p,
        stop=stop_tuple,
        stream=payload.stream,
        tools=payload.tools,
        tool_choice=payload.tool_choice,
        response_format=payload.response_format,
        provider_extensions=payload.provider_extensions,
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
            active_stream.iter_sse_events(is_disconnected=request.is_disconnected),
            media_type="text/event-stream",
            headers=active_stream.response_headers(),
        )

    result = await orchestrator.execute_chat_completion(
        request_id=req_id,
        principal=principal,
        request=normalized_req,
    )
    resp = result.response

    usage_obj: dict[str, Any] | None = None
    if resp.usage.is_complete:
        usage_obj = {
            "prompt_tokens": resp.usage.prompt_tokens or 0,
            "completion_tokens": resp.usage.completion_tokens or 0,
            "total_tokens": resp.usage.total_tokens or 0,
        }
        if (
            resp.usage.cache_creation_input_tokens is not None
            or resp.usage.cache_read_input_tokens is not None
        ):
            usage_obj["cache_creation_input_tokens"] = resp.usage.cache_creation_input_tokens
            usage_obj["cache_read_input_tokens"] = resp.usage.cache_read_input_tokens

    message_obj: dict[str, Any] = {
        "role": "assistant",
        "content": resp.content if (resp.content or not resp.tool_calls) else None,
    }
    if resp.tool_calls:
        message_obj["tool_calls"] = [dict(tc) for tc in resp.tool_calls]

    provider_str = str(resp.provider)
    body: dict[str, Any] = {
        "id": resp.id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": resp.model,
        "choices": [
            {
                "index": 0,
                "message": message_obj,
                "finish_reason": resp.finish_reason,
            }
        ],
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
