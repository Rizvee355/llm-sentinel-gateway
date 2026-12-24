"""Shared helpers for OpenAI-style message serialization and tool_calls normalization."""

from __future__ import annotations

from typing import Any

from sentinel.core.interfaces.providers import ChatMessage


def serialize_openai_message(msg: ChatMessage) -> dict[str, Any]:
    """Serialize a normalized ChatMessage to an OpenAI-compatible message dict."""
    out: dict[str, Any] = {"role": msg.role}
    if msg.role == "assistant" and msg.tool_calls and not msg.content:
        out["content"] = None
    else:
        out["content"] = msg.content
    if msg.name:
        out["name"] = msg.name
    if msg.tool_call_id:
        out["tool_call_id"] = msg.tool_call_id
    if msg.tool_calls:
        out["tool_calls"] = [dict(tc) for tc in msg.tool_calls]
    return out


def extract_openai_tool_calls(message: Any) -> tuple[dict[str, Any], ...]:
    """Extract and sanitize OpenAI-format ``tool_calls`` from an assistant message object."""
    if not isinstance(message, dict):
        return ()
    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return ()
    normalized: list[dict[str, Any]] = []
    for idx, call in enumerate(raw_calls):
        if not isinstance(call, dict):
            continue
        fn = call.get("function")
        if not isinstance(fn, dict):
            continue
        name = fn.get("name")
        arguments = fn.get("arguments")
        if not isinstance(name, str) or not name:
            continue
        normalized.append(
            {
                "id": str(call.get("id") or f"call_{idx}"),
                "type": str(call.get("type") or "function"),
                "function": {
                    "name": name,
                    "arguments": arguments if isinstance(arguments, str) else "{}",
                },
            }
        )
    return tuple(normalized)


def extract_openai_delta_tool_calls(delta: Any) -> tuple[dict[str, Any], ...]:
    """Extract streaming ``delta.tool_calls`` fragments from an OpenAI SSE delta dict."""
    if not isinstance(delta, dict):
        return ()
    raw_calls = delta.get("tool_calls")
    if not isinstance(raw_calls, list):
        return ()
    normalized: list[dict[str, Any]] = []
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {}
        if isinstance(item.get("index"), int):
            entry["index"] = item["index"]
        if isinstance(item.get("id"), str) and item["id"]:
            entry["id"] = item["id"]
        if isinstance(item.get("type"), str) and item["type"]:
            entry["type"] = item["type"]
        fn = item.get("function")
        if isinstance(fn, dict):
            fn_out: dict[str, str] = {}
            if isinstance(fn.get("name"), str) and fn["name"]:
                fn_out["name"] = fn["name"]
            if isinstance(fn.get("arguments"), str):
                fn_out["arguments"] = fn["arguments"]
            if fn_out:
                entry["function"] = fn_out
        if entry:
            normalized.append(entry)
    return tuple(normalized)
