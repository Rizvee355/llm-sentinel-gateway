"""E2E tests for tool_calls normalization, native /v1/messages ingress, and multimodal rejection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from sentinel.config import Settings
from sentinel.core.interfaces.providers import ChatMessage
from sentinel.main import create_app, run_migrations
from sentinel.modules.providers.anthropic import ANTHROPIC_BASE_URL
from sentinel.modules.providers.openai import OPENAI_BASE_URL
from sentinel.modules.usage.service import estimate_input_tokens


def _setup_client_and_pricing(
    client: TestClient,
    admin: dict[str, str],
    *,
    budget_limit: int = 5_000_000,
) -> tuple[str, str]:
    user_id = client.post("/v1/admin/users", json={"name": "ToolsUser"}, headers=admin).json()["id"]
    raw_key = client.post(
        "/v1/admin/api-keys",
        json={"user_id": user_id, "name": "tools-key"},
        headers=admin,
    ).json()["api_key"]
    assert (
        client.post(
            "/v1/admin/budgets",
            json={
                "name": "Tools Cap",
                "scope": "user",
                "scope_id": user_id,
                "period": "daily",
                "limit_micro_usd": budget_limit,
            },
            headers=admin,
        ).status_code
        == 201
    )
    for prov, model in [
        ("openai", "gpt-4.1-mini"),
        ("anthropic", "claude-sonnet-4-20250514"),
    ]:
        assert (
            client.post(
                "/v1/admin/pricing",
                json={
                    "provider": prov,
                    "model_id": model,
                    "input_price_per_million_micro_usd": 1_000_000,
                    "output_price_per_million_micro_usd": 2_000_000,
                    "source": "unit-test",
                },
                headers=admin,
            ).status_code
            == 201
        )
    return user_id, raw_key


@pytest.mark.unit
def test_estimate_input_tokens_counts_tools_and_tool_calls() -> None:
    base_msgs = (ChatMessage(role="user", content="Check weather"),)
    base_est = estimate_input_tokens(base_msgs)
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Retrieve current weather for a city",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            },
        }
    ]
    with_tools_est = estimate_input_tokens(base_msgs, tools=tools)
    assert with_tools_est > base_est

    history_msgs = (
        *base_msgs,
        ChatMessage(
            role="assistant",
            content="",
            tool_calls=(
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "get_weather", "arguments": '{"city":"Dhaka"}'},
                },
            ),
        ),
        ChatMessage(role="tool", content='{"temp_c":28}', tool_call_id="call_1"),
    )
    assert estimate_input_tokens(history_msgs) > base_est


@pytest.mark.e2e
def test_openai_tool_calls_sync_streaming_and_multiturn_roundtrip(
    tmp_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-test-openai-tools-1234567890abcdef")
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-tools-key",  # type: ignore[arg-type]
        api_key_pepper="pepper-tools-key",  # type: ignore[arg-type]
    )
    app = create_app(settings)
    admin = {"X-Admin-Key": "admin-tools-key"}

    captured_payloads: list[dict[str, Any]] = []

    with TestClient(app) as client:
        _, raw_key = _setup_client_and_pricing(client, admin)
        auth = {"Authorization": f"Bearer {raw_key}"}

        with respx.mock(assert_all_called=False) as mock:

            def _openai_handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                captured_payloads.append(body)
                if body.get("stream"):
                    sse = (
                        'data: {"id":"chatcmpl-stream-tc","choices":[{"index":0,"delta":'
                        '{"role":"assistant","tool_calls":[{"index":0,"id":"call_s1",'
                        '"type":"function","function":{"name":"get_weather","arguments":""}}]}}]}\n\n'
                        'data: {"id":"chatcmpl-stream-tc","choices":[{"index":0,"delta":'
                        '{"tool_calls":[{"index":0,"function":{"arguments":"{\\"city\\":\\"Dhaka\\"}"}}]}}]}\n\n'
                        'data: {"id":"chatcmpl-stream-tc","choices":[{"index":0,"delta":{},'
                        '"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":40,'
                        '"completion_tokens":15,"total_tokens":55}}\n\n'
                        "data: [DONE]\n\n"
                    )
                    return httpx.Response(
                        200,
                        content=sse.encode("utf-8"),
                        headers={"content-type": "text/event-stream"},
                    )
                if any(m.get("role") == "tool" for m in body["messages"]):
                    return httpx.Response(
                        200,
                        json={
                            "id": "chatcmpl-tool-final",
                            "model": "gpt-4.1-mini",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {
                                        "role": "assistant",
                                        "content": "It is 28C in Dhaka.",
                                    },
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 60,
                                "completion_tokens": 10,
                                "total_tokens": 70,
                            },
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-tool-1",
                        "model": "gpt-4.1-mini",
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_123",
                                            "type": "function",
                                            "function": {
                                                "name": "get_weather",
                                                "arguments": '{"city":"Dhaka"}',
                                            },
                                        }
                                    ],
                                },
                                "finish_reason": "tool_calls",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 35,
                            "completion_tokens": 12,
                            "total_tokens": 47,
                        },
                    },
                )

            mock.post(f"{OPENAI_BASE_URL}/chat/completions").mock(side_effect=_openai_handler)

            tools_def = [
                {
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "description": "Get city weather",
                        "parameters": {
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                            "required": ["city"],
                        },
                    },
                }
            ]

            # 1. Sync tool_calls request (using text block array content to verify flattening)
            resp1 = client.post(
                "/v1/chat/completions",
                headers=auth,
                json={
                    "model": "openai:gpt-4.1-mini",
                    "messages": [
                        {"role": "user", "content": [{"type": "text", "text": "Weather in Dhaka?"}]}
                    ],
                    "tools": tools_def,
                    "tool_choice": "auto",
                    "max_tokens": 128,
                },
            )
            assert resp1.status_code == 200, resp1.text
            data1 = resp1.json()
            assert data1["choices"][0]["finish_reason"] == "tool_calls"
            assert data1["choices"][0]["message"]["content"] is None
            assert data1["choices"][0]["message"]["tool_calls"][0]["id"] == "call_123"
            assert captured_payloads[0]["tool_choice"] == "auto"

            # 2. Multi-turn follow-up with assistant tool_calls + role=tool result
            resp2 = client.post(
                "/v1/chat/completions",
                headers=auth,
                json={
                    "model": "openai:gpt-4.1-mini",
                    "messages": [
                        {"role": "user", "content": "Weather in Dhaka?"},
                        data1["choices"][0]["message"],
                        {
                            "role": "tool",
                            "tool_call_id": "call_123",
                            "content": '{"temp_c":28}',
                        },
                    ],
                    "tools": tools_def,
                    "max_tokens": 128,
                },
            )
            assert resp2.status_code == 200, resp2.text
            assert resp2.json()["choices"][0]["message"]["content"] == "It is 28C in Dhaka."
            assert captured_payloads[1]["messages"][2]["tool_call_id"] == "call_123"

            # 3. Streaming tool_calls
            with client.stream(
                "POST",
                "/v1/chat/completions",
                headers=auth,
                json={
                    "model": "openai:gpt-4.1-mini",
                    "messages": [{"role": "user", "content": "Stream weather call"}],
                    "tools": tools_def,
                    "stream": True,
                    "max_tokens": 128,
                },
            ) as sresp:
                assert sresp.status_code == 200
                body_text = "".join(sresp.iter_text())
            assert '"tool_calls"' in body_text
            assert '"finish_reason":"tool_calls"' in body_text
            assert "data: [DONE]" in body_text

            # 4. Explicit rejection of multimodal image_url blocks
            bad_mm = client.post(
                "/v1/chat/completions",
                headers=auth,
                json={
                    "model": "openai:gpt-4.1-mini",
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "Describe"},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": "https://example.com/a.png"},
                                },
                            ],
                        }
                    ],
                },
            )
            assert bad_mm.status_code == 400
            assert bad_mm.json()["error"]["code"] == "multimodal_unsupported"


@pytest.mark.e2e
def test_anthropic_native_v1_messages_sync_streaming_tools_budget_and_errors(
    tmp_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-test-anthropic-messages-123456")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-test-openai-cross-1234567890abcdef")
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-anth-key",  # type: ignore[arg-type]
        api_key_pepper="pepper-anth-key",  # type: ignore[arg-type]
    )
    app = create_app(settings)
    admin = {"X-Admin-Key": "admin-anth-key"}

    captured_anthropic: list[dict[str, Any]] = []

    with TestClient(app) as client:
        _, raw_key = _setup_client_and_pricing(client, admin, budget_limit=2_000_000)
        anth_headers = {
            "x-api-key": raw_key,
            "anthropic-version": "2023-06-01",
        }

        with respx.mock(assert_all_called=False) as mock:

            def _anthropic_handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                captured_anthropic.append(body)
                if body.get("stream"):
                    sse = (
                        "event: message_start\n"
                        'data: {"type":"message_start","message":{"id":"msg_stream_1",'
                        '"usage":{"input_tokens":30,"output_tokens":0}}}\n\n'
                        "event: content_block_start\n"
                        'data: {"type":"content_block_start","index":0,'
                        '"content_block":{"type":"text","text":""}}\n\n'
                        "event: content_block_delta\n"
                        'data: {"type":"content_block_delta","index":0,'
                        '"delta":{"type":"text_delta","text":"Checking "}}\n\n'
                        "event: content_block_start\n"
                        'data: {"type":"content_block_start","index":1,'
                        '"content_block":{"type":"tool_use","id":"toolu_s1","name":"lookup","input":{}}}\n\n'
                        "event: content_block_delta\n"
                        'data: {"type":"content_block_delta","index":1,'
                        '"delta":{"type":"input_json_delta","partial_json":"{\\"q\\":\\"x\\"}"}}\n\n'
                        "event: message_delta\n"
                        'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},'
                        '"usage":{"output_tokens":20}}\n\n'
                        "event: message_stop\n"
                        'data: {"type":"message_stop"}\n\n'
                    )
                    return httpx.Response(
                        200,
                        content=sse.encode("utf-8"),
                        headers={"content-type": "text/event-stream"},
                    )
                if any(
                    isinstance(b, dict) and b.get("type") == "tool_result"
                    for m in body["messages"]
                    for b in (m.get("content") or [])
                ):
                    return httpx.Response(
                        200,
                        json={
                            "id": "msg_done_2",
                            "type": "message",
                            "role": "assistant",
                            "model": "claude-sonnet-4-20250514",
                            "content": [{"type": "text", "text": "Result confirmed."}],
                            "stop_reason": "end_turn",
                            "usage": {"input_tokens": 50, "output_tokens": 8},
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "id": "msg_tool_1",
                        "type": "message",
                        "role": "assistant",
                        "model": "claude-sonnet-4-20250514",
                        "content": [
                            {"type": "text", "text": "Let me look that up."},
                            {
                                "type": "tool_use",
                                "id": "toolu_abc",
                                "name": "lookup",
                                "input": {"q": "sentinel"},
                            },
                        ],
                        "stop_reason": "tool_use",
                        "usage": {
                            "input_tokens": 25,
                            "output_tokens": 18,
                            "cache_read_input_tokens": 5,
                        },
                    },
                )

            mock.post(f"{ANTHROPIC_BASE_URL}/messages").mock(side_effect=_anthropic_handler)

            # 1. Missing auth -> 401 Anthropic error envelope
            no_auth = client.post(
                "/v1/messages",
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "max_tokens": 64,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            assert no_auth.status_code == 401
            assert no_auth.json()["type"] == "error"
            assert no_auth.json()["error"]["type"] == "authentication_error"

            # 2. Sync /v1/messages with x-api-key, system block, tools, and tool_use response
            tools = [
                {
                    "name": "lookup",
                    "description": "Lookup docs",
                    "input_schema": {
                        "type": "object",
                        "properties": {"q": {"type": "string"}},
                        "required": ["q"],
                    },
                }
            ]
            resp = client.post(
                "/v1/messages",
                headers=anth_headers,
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "max_tokens": 128,
                    "system": [{"type": "text", "text": "Be concise."}],
                    "messages": [{"role": "user", "content": "Find sentinel"}],
                    "tools": tools,
                    "tool_choice": {"type": "auto"},
                },
            )
            assert resp.status_code == 200, resp.text
            payload = resp.json()
            assert payload["type"] == "message"
            assert payload["stop_reason"] == "tool_use"
            assert payload["content"][0] == {"type": "text", "text": "Let me look that up."}
            assert payload["content"][1] == {
                "type": "tool_use",
                "id": "toolu_abc",
                "name": "lookup",
                "input": {"q": "sentinel"},
            }
            assert payload["usage"]["input_tokens"] == 30  # 25 + 5 cache_read conservative total
            assert payload["usage"]["output_tokens"] == 18
            assert captured_anthropic[0]["tools"][0]["name"] == "lookup"
            assert captured_anthropic[0]["tool_choice"] == {"type": "auto"}

            # 3. Follow-up turn with assistant tool_use + user tool_result
            resp2 = client.post(
                "/v1/messages",
                headers=anth_headers,
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "max_tokens": 128,
                    "messages": [
                        {"role": "user", "content": "Find sentinel"},
                        {"role": "assistant", "content": payload["content"]},
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": "toolu_abc",
                                    "content": "Found it.",
                                }
                            ],
                        },
                    ],
                    "tools": tools,
                },
            )
            assert resp2.status_code == 200, resp2.text
            assert resp2.json()["content"][0]["text"] == "Result confirmed."
            assert resp2.json()["stop_reason"] == "end_turn"

            # 4. Streaming typed Anthropic SSE (text + tool_use input_json_delta)
            with client.stream(
                "POST",
                "/v1/messages",
                headers=anth_headers,
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "max_tokens": 128,
                    "messages": [{"role": "user", "content": "Stream tool"}],
                    "tools": tools,
                    "stream": True,
                },
            ) as sresp:
                assert sresp.status_code == 200
                sse_text = "".join(sresp.iter_text())
            assert "event: message_start" in sse_text
            assert '"type":"text_delta","text":"Checking "' in sse_text
            assert '"type":"tool_use","id":"toolu_s1","name":"lookup"' in sse_text
            assert '"type":"input_json_delta"' in sse_text
            assert '"stop_reason":"tool_use"' in sse_text
            assert "event: message_stop" in sse_text

            # 5. Multimodal image block explicitly rejected with 400 Anthropic error
            img_resp = client.post(
                "/v1/messages",
                headers=anth_headers,
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "max_tokens": 64,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": "image/png",
                                        "data": "AAAA",
                                    },
                                }
                            ],
                        }
                    ],
                },
            )
            assert img_resp.status_code == 400
            assert img_resp.json()["type"] == "error"
            assert img_resp.json()["error"]["type"] == "invalid_request_error"
            assert img_resp.json()["error"]["code"] == "multimodal_unsupported"

            # 6. Budget denial returns 402 in Anthropic error envelope before upstream dispatch
            prior_calls = len(captured_anthropic)
            denied = client.post(
                "/v1/messages",
                headers=anth_headers,
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "max_tokens": 16_384,  # Exceeds remaining daily budget at 2M micro-USD/M tokens
                    "messages": [{"role": "user", "content": "Too expensive"}],
                },
            )
            # Note: ceiling is 8192 by default; lower budget via new tiny key to test exact 402
            assert denied.status_code in (400, 402)
            assert len(captured_anthropic) == prior_calls

            # Create a tight-budget user to verify exact 402 pre-dispatch block
            _, tight_key = _setup_client_and_pricing(client, admin, budget_limit=10)
            denied_402 = client.post(
                "/v1/messages",
                headers={"x-api-key": tight_key, "anthropic-version": "2023-06-01"},
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "max_tokens": 128,
                    "messages": [{"role": "user", "content": "Over cap"}],
                },
            )
            assert denied_402.status_code == 402
            assert denied_402.json()["type"] == "error"
            assert denied_402.json()["error"]["code"] == "budget_exceeded"
            assert len(captured_anthropic) == prior_calls


@pytest.mark.integration
def test_run_migrations_helper_creates_schema_from_scratch(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "standalone.db"
    run_migrations(f"sqlite:///{db_path}")
    assert db_path.is_file()
