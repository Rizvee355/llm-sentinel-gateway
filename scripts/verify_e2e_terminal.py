#!/usr/bin/env python3
"""Live-process terminal end-to-end verification suite for LLM Sentinel Gateway.

Starts:
  1. A fresh temporary SQLite database migrated via `alembic upgrade head`.
  2. A deterministic local mock HTTP server (`ThreadingHTTPServer` on 127.0.0.1)
     emulating OpenAI-compatible, OpenAI, Anthropic Messages, Gemini, and OpenRouter
     endpoints (including SSE streaming, 429 transient errors, 401 auth errors,
     and post-dispatch read timeouts).
  3. The actual FastAPI/Uvicorn gateway process as a child process.

Then exercises real HTTP traffic against the live gateway process and verifies
persisted SQLite rows, admin APIs, budget concurrency, fallback semantics,
streaming reconciliation, and all six provider integrations.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class MockProviderState:
    lock: threading.Lock = field(default_factory=threading.Lock)
    calls_by_path: dict[str, int] = field(default_factory=dict)
    primary_mode: str = "ok"  # ok | rate_limit | auth_error | timeout
    secondary_mode: str = "ok"

    def record_call(self, path: str) -> None:
        with self.lock:
            self.calls_by_path[path] = self.calls_by_path.get(path, 0) + 1

    def count(self, path: str) -> int:
        with self.lock:
            return self.calls_by_path.get(path, 0)


def _start_mock_provider_server() -> tuple[ThreadingHTTPServer, int, MockProviderState]:
    state = MockProviderState()

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode()
            try:
                self.send_response(status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                return

        def _send_sse(self, raw_bytes: bytes) -> None:
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw_bytes)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw_bytes)
            except (BrokenPipeError, ConnectionResetError):
                return

        def do_GET(self) -> None:
            state.record_call(self.path)
            if self.path.endswith("/models"):
                self._send_json(
                    200,
                    {
                        "object": "list",
                        "data": [{"id": "qwen3:8b"}, {"id": "custom-model"}],
                    },
                )
                return
            self._send_json(404, {"error": {"message": "not found"}})

        def do_POST(self) -> None:
            state.record_call(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode() or "{}")

            # 1. Local Ollama / custom-primary / custom-secondary / OpenAI / OpenRouter
            if self.path in (
                "/ollama/v1/chat/completions",
                "/custom-primary/v1/chat/completions",
                "/custom-secondary/v1/chat/completions",
                "/openai/v1/chat/completions",
                "/openrouter/api/v1/chat/completions",
            ):
                if self.path == "/custom-primary/v1/chat/completions":
                    if state.primary_mode == "rate_limit":
                        self._send_json(429, {"error": {"message": "upstream rate limited"}})
                        return
                    if state.primary_mode == "auth_error":
                        self._send_json(401, {"error": {"message": "invalid provider key"}})
                        return
                    if state.primary_mode == "timeout":
                        time.sleep(2.2)
                        self._send_json(200, {"id": "late"})
                        return

                model = body.get("model", "qwen3:8b")
                if body.get("stream") is True:
                    sse = (
                        f'data: {{"id":"chatcmpl-s1","model":"{model}",'
                        ' "choices":[{"delta":{"role":"assistant","content":"Hello "}}]}\n\n'
                        f'data: {{"id":"chatcmpl-s1","model":"{model}",'
                        ' "choices":[{"delta":{"content":"Sentinel!"},"finish_reason":"stop"}]}\n\n'
                        'data: {"id":"chatcmpl-s1","choices":[],"usage":'
                        '{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}}\n\n'
                        "data: [DONE]\n\n"
                    ).encode()
                    self._send_sse(sse)
                    return

                self._send_json(
                    200,
                    {
                        "id": f"chatcmpl-{model}",
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": f"Mock OK from {self.path} ({model})",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 100,
                            "completion_tokens": 50,
                            "total_tokens": 150,
                        },
                    },
                )
                return

            # 2. Anthropic Messages wire format
            if self.path == "/anthropic/v1/messages":
                if body.get("stream") is True:
                    sse = (
                        b"event: message_start\n"
                        b'data: {"type":"message_start","message":{"id":"msg_mock_s1",'
                        b'"model":"claude-sonnet-4-20250514","usage":{"input_tokens":12,'
                        b'"cache_creation_input_tokens":4,"cache_read_input_tokens":2}}}\n\n'
                        b"event: content_block_delta\n"
                        b'data: {"type":"content_block_delta","index":0,'
                        b'"delta":{"type":"text_delta","text":"Anthropic TCP OK"}}\n\n'
                        b"event: message_delta\n"
                        b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
                        b'"usage":{"output_tokens":6}}\n\n'
                        b"event: message_stop\n"
                        b'data: {"type":"message_stop"}\n\n'
                    )
                    self._send_sse(sse)
                    return
                self._send_json(
                    200,
                    {
                        "id": "msg_mock_1",
                        "model": body.get("model", "claude-sonnet-4-20250514"),
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "Anthropic TCP sync OK"}],
                        "usage": {
                            "input_tokens": 40,
                            "output_tokens": 20,
                            "cache_creation_input_tokens": 5,
                            "cache_read_input_tokens": 5,
                        },
                    },
                )
                return

            # 3. Gemini generateContent / streamGenerateContent wire format
            if self.path.startswith("/gemini/v1beta/models/"):
                if ":streamGenerateContent" in self.path:
                    sse = (
                        b'data: {"candidates":[{"content":{"role":"model",'
                        b'"parts":[{"text":"Gemini TCP stream OK"}]},'
                        b'"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":15,'
                        b'"candidatesTokenCount":5,"totalTokenCount":20}}\n\n'
                    )
                    self._send_sse(sse)
                    return
                self._send_json(
                    200,
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": "Gemini TCP sync OK"}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 30,
                            "candidatesTokenCount": 15,
                            "totalTokenCount": 45,
                        },
                    },
                )
                return

            self._send_json(404, {"error": {"message": f"unknown path {self.path}"}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, state


async def _verify_all_six_provider_adapters_over_real_http(mock_port: int) -> dict[str, Any]:
    """Exercise all 6 provider adapters over real local TCP HTTP (and boto3 stub for Bedrock).

    Built-in adapters keep their exact production HTTPS base URLs and SSRF allowlists intact;
    a test-only httpx AsyncBaseTransport forwards the serialized wire request over real TCP
    sockets to the deterministic local mock server on 127.0.0.1.
    """
    from sentinel.core.interfaces.credentials import ResolvedCredential
    from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
    from sentinel.modules.providers.anthropic import AnthropicAdapter
    from sentinel.modules.providers.bedrock import BedrockAdapter
    from sentinel.modules.providers.custom import (
        CustomOpenAICompatibleAdapter,
        CustomProviderConfig,
    )
    from sentinel.modules.providers.gemini import GeminiAdapter
    from sentinel.modules.providers.openai import OpenAIAdapter
    from sentinel.modules.providers.openrouter import OpenRouterAdapter
    from sentinel.modules.providers.ssrf import CustomEndpointPolicy

    class _LoopbackForwardTransport(httpx.AsyncBaseTransport):
        def __init__(self, prefix: str) -> None:
            self._prefix = prefix
            self._inner = httpx.AsyncHTTPTransport()

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            rewritten_url = request.url.copy_with(
                scheme="http",
                host="127.0.0.1",
                port=mock_port,
                path=f"{self._prefix}{request.url.path}",
            )
            headers = httpx.Headers(request.headers)
            headers["host"] = f"127.0.0.1:{mock_port}"
            forwarded = httpx.Request(
                method=request.method,
                url=rewritten_url,
                headers=headers,
                content=request.read(),
                extensions=request.extensions,
            )
            return await self._inner.handle_async_request(forwarded)

        async def aclose(self) -> None:
            await self._inner.aclose()

    results: dict[str, Any] = {}
    loopback_hosts = frozenset({"127.0.0.1"})

    # 1. Gemini over real TCP HTTP (official HTTPS base_url + production SSRF check intact)
    async with httpx.AsyncClient(transport=_LoopbackForwardTransport("/gemini")) as g_client:
        gemini = GeminiAdapter(http_client=g_client)
        g_req = NormalizedChatRequest(
            model="gemini-2.5-flash",
            messages=(ChatMessage(role="user", content="ping"),),
            max_tokens=32,
        )
        g_cred = ResolvedCredential(provider="gemini", api_key="test-gemini", source="env")
        g_resp = await gemini.generate(g_req, g_cred, timeout_seconds=5.0)
        g_chunks = [c async for c in gemini.stream(g_req, g_cred, timeout_seconds=5.0)]
        assert g_resp.content == "Gemini TCP sync OK"
        assert g_resp.usage is not None and g_resp.usage.total_tokens == 45
        assert any("Gemini TCP stream OK" in c.delta_content for c in g_chunks)
        results["gemini"] = {"sync": "ok", "stream": "ok", "tokens": g_resp.usage.total_tokens}

    # 2. OpenRouter over real TCP HTTP
    async with httpx.AsyncClient(transport=_LoopbackForwardTransport("/openrouter")) as or_client:
        openrouter = OpenRouterAdapter(http_client=or_client)
        or_req = NormalizedChatRequest(
            model="openai/gpt-4o-mini",
            messages=(ChatMessage(role="user", content="ping"),),
            max_tokens=32,
        )
        or_cred = ResolvedCredential(provider="openrouter", api_key="test-or", source="env")
        or_resp = await openrouter.generate(or_req, or_cred, timeout_seconds=5.0)
        or_chunks = [c async for c in openrouter.stream(or_req, or_cred, timeout_seconds=5.0)]
        assert "Mock OK" in or_resp.content
        assert or_resp.usage is not None and or_resp.usage.total_tokens == 150
        assert any("Sentinel!" in c.delta_content for c in or_chunks)
        results["openrouter"] = {"sync": "ok", "stream": "ok", "tokens": or_resp.usage.total_tokens}

    # 3. AWS Bedrock with deterministic boto3 stub client
    class _FakeBedrockClient:
        def converse(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "ResponseMetadata": {"RequestId": "br-e2e-1"},
                "stopReason": "end_turn",
                "output": {"message": {"content": [{"text": "Bedrock Converse stub OK"}]}},
                "usage": {"inputTokens": 25, "outputTokens": 15, "totalTokens": 40},
            }

        def converse_stream(self, **kwargs: Any) -> dict[str, Any]:
            return {
                "ResponseMetadata": {"RequestId": "br-e2e-s1"},
                "stream": [
                    {"contentBlockDelta": {"delta": {"text": "Bedrock stream OK"}}},
                    {"messageStop": {"stopReason": "end_turn"}},
                    {
                        "metadata": {
                            "usage": {"inputTokens": 10, "outputTokens": 5, "totalTokens": 15}
                        }
                    },
                ],
            }

    bedrock = BedrockAdapter(
        default_region="us-east-1",
        client_factory=lambda _cred, _timeout: _FakeBedrockClient(),
    )
    br_req = NormalizedChatRequest(
        model="amazon.nova-lite-v1:0",
        messages=(ChatMessage(role="user", content="ping"),),
        max_tokens=32,
    )
    br_cred = ResolvedCredential(provider="bedrock", aws_region="us-east-1", source="aws_chain")
    br_resp = await bedrock.generate(br_req, br_cred, timeout_seconds=5.0)
    br_chunks = [c async for c in bedrock.stream(br_req, br_cred, timeout_seconds=5.0)]
    assert br_resp.content == "Bedrock Converse stub OK"
    assert br_resp.usage is not None and br_resp.usage.total_tokens == 40
    assert any("Bedrock stream OK" in c.delta_content for c in br_chunks)
    results["bedrock"] = {"sync": "ok", "stream": "ok", "tokens": br_resp.usage.total_tokens}

    # 4. Native OpenAI over real TCP HTTP
    async with httpx.AsyncClient(transport=_LoopbackForwardTransport("/openai")) as oa_client:
        openai = OpenAIAdapter(http_client=oa_client)
        oa_req = NormalizedChatRequest(
            model="gpt-4.1-mini",
            messages=(ChatMessage(role="user", content="ping"),),
            max_tokens=32,
        )
        oa_cred = ResolvedCredential(provider="openai", api_key="sk-proj-test", source="env")
        oa_resp = await openai.generate(oa_req, oa_cred, timeout_seconds=5.0)
        oa_chunks = [c async for c in openai.stream(oa_req, oa_cred, timeout_seconds=5.0)]
        assert "Mock OK" in oa_resp.content
        assert oa_resp.usage is not None and oa_resp.usage.total_tokens == 150
        assert any("Sentinel!" in c.delta_content for c in oa_chunks)
        results["openai"] = {"sync": "ok", "stream": "ok", "tokens": oa_resp.usage.total_tokens}

    # 5. Native Anthropic Messages over real TCP HTTP
    async with httpx.AsyncClient(transport=_LoopbackForwardTransport("/anthropic")) as an_client:
        anthropic = AnthropicAdapter(http_client=an_client)
        an_req = NormalizedChatRequest(
            model="claude-sonnet-4-20250514",
            messages=(
                ChatMessage(role="system", content="Be concise."),
                ChatMessage(role="user", content="ping"),
            ),
            max_tokens=32,
        )
        an_cred = ResolvedCredential(provider="anthropic", api_key="sk-ant-test", source="env")
        an_resp = await anthropic.generate(an_req, an_cred, timeout_seconds=5.0)
        an_chunks = [c async for c in anthropic.stream(an_req, an_cred, timeout_seconds=5.0)]
        assert an_resp.content == "Anthropic TCP sync OK"
        # 40 input + 5 cache_creation + 5 cache_read = 50 prompt_tokens, 20 completion = 70 total
        assert an_resp.usage is not None and an_resp.usage.prompt_tokens == 50
        assert an_resp.usage.cache_creation_input_tokens == 5
        assert an_resp.usage.cache_read_input_tokens == 5
        assert any("Anthropic TCP OK" in c.delta_content for c in an_chunks)
        results["anthropic"] = {"sync": "ok", "stream": "ok", "tokens": an_resp.usage.total_tokens}

    # 6. Custom OpenAI-compatible over real TCP HTTP
    from sentinel.core.models import ModelCapabilities

    custom = CustomOpenAICompatibleAdapter(
        config=CustomProviderConfig(
            provider_id="local-ollama",
            display_name="Local Ollama",
            base_url=f"http://127.0.0.1:{mock_port}/ollama/v1",
            default_model="qwen3:8b",
            models=(ModelCapabilities(provider="local-ollama", model_id="qwen3:8b"),),
            requires_api_key=False,
            allow_insecure_http=True,
            allow_private_network=True,
        ),
        endpoint_policy=CustomEndpointPolicy(
            allow_local_http_providers=True,
            trusted_local_hosts=loopback_hosts,
        ),
    )
    cu_req = NormalizedChatRequest(
        model="qwen3:8b",
        messages=(ChatMessage(role="user", content="ping"),),
        max_tokens=32,
    )
    cu_cred = ResolvedCredential(provider="local-ollama", api_key=None, source="none")
    cu_resp = await custom.generate(cu_req, cu_cred, timeout_seconds=5.0)
    cu_chunks = [c async for c in custom.stream(cu_req, cu_cred, timeout_seconds=5.0)]
    assert "Mock OK" in cu_resp.content
    assert cu_resp.usage is not None and cu_resp.usage.total_tokens == 150
    assert any("Sentinel!" in c.delta_content for c in cu_chunks)
    results["custom"] = {"sync": "ok", "stream": "ok", "tokens": cu_resp.usage.total_tokens}

    return results


async def _run_concurrency_burst(
    gateway_url: str,
    api_key: str,
    count: int = 16,
) -> tuple[int, int]:
    async with httpx.AsyncClient(base_url=gateway_url, timeout=15.0) as client:
        tasks = [
            client.post(
                "/v1/chat/completions",
                json={
                    "model": "local-ollama:qwen3:8b",
                    "messages": [{"role": "user", "content": f"concurrent req {i}"}],
                    "max_tokens": 100,
                },
                headers={"Authorization": f"Bearer {api_key}"},
            )
            for i in range(count)
        ]
        responses = await asyncio.gather(*tasks)
    ok_200 = sum(1 for r in responses if r.status_code == 200)
    denied_402 = sum(1 for r in responses if r.status_code == 402)
    other = [r.status_code for r in responses if r.status_code not in (200, 402)]
    assert not other, f"Unexpected HTTP statuses during concurrency burst: {other}"
    return ok_200, denied_402


def main() -> int:
    summary: dict[str, Any] = {"checks": {}}
    mock_server, mock_port, mock_state = _start_mock_provider_server()
    gateway_port = _free_port()
    gateway_url = f"http://127.0.0.1:{gateway_port}"
    admin_key = "e2e-terminal-admin-key-987654"
    admin_headers = {"X-Admin-Key": admin_key}

    with tempfile.TemporaryDirectory(prefix="sentinel-e2e-") as tmp_dir:
        db_path = Path(tmp_dir) / "sentinel_e2e.db"
        db_url = f"sqlite:///{db_path}"

        env = os.environ.copy()
        env.update(
            {
                "SENTINEL_ENV": "development",
                "SENTINEL_DATABASE_URL": db_url,
                "SENTINEL_ADMIN_API_KEY": admin_key,
                "SENTINEL_API_KEY_PEPPER": "e2e-terminal-pepper-987654",
                "SENTINEL_LOG_LEVEL": "INFO",
                "SENTINEL_LOG_FORMAT": "json",
                "SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS": "true",
                "SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS": '["127.0.0.1"]',
                "SENTINEL_CUSTOM_PROVIDER_CUSTOM_PRIMARY_API_KEY": "custom-primary-secret-token",
                "SENTINEL_CUSTOM_PROVIDER_CUSTOM_SECONDARY_API_KEY": (
                    "custom-secondary-secret-token"
                ),
            }
        )

        # Step 0: Run real Alembic migrations
        mig = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert mig.returncode == 0, f"Alembic failed:\n{mig.stdout}\n{mig.stderr}"
        summary["checks"]["alembic_upgrade"] = "PASS"

        # Start actual Uvicorn gateway process
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "sentinel.main:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(gateway_port),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            # Wait for /health and /ready
            with httpx.Client(base_url=gateway_url, timeout=10.0) as client:
                ready = False
                for _ in range(50):
                    try:
                        h = client.get("/health")
                        r = client.get("/ready")
                        if h.status_code == 200 and r.status_code == 200:
                            ready = True
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                assert ready, "Uvicorn gateway did not become ready in time"
                summary["checks"]["uvicorn_startup_health_ready"] = "PASS"

                # 1. Create user & gateway API key
                user_res = client.post(
                    "/v1/admin/users",
                    json={"name": "TerminalE2EUser"},
                    headers=admin_headers,
                )
                assert user_res.status_code == 201
                user_id = user_res.json()["id"]

                key_res = client.post(
                    "/v1/admin/api-keys",
                    json={
                        "user_id": user_id,
                        "name": "e2e-main-key",
                        "rate_limit_rpm": 200,
                        "max_concurrency": 32,
                    },
                    headers=admin_headers,
                )
                assert key_res.status_code == 201
                raw_key = key_res.json()["api_key"]
                key_id = key_res.json()["metadata"]["id"]
                auth_headers = {"Authorization": f"Bearer {raw_key}"}

                # Register local-ollama (no API key) + custom-primary + custom-secondary
                for prov_payload in [
                    {
                        "provider_id": "local-ollama",
                        "display_name": "Local Ollama Mock",
                        "base_url": f"http://127.0.0.1:{mock_port}/ollama/v1",
                        "default_model": "qwen3:8b",
                        "models": ["qwen3:8b"],
                        "requires_api_key": False,
                        "allow_insecure_http": True,
                        "allow_private_network": True,
                        "timeout_seconds": 5,
                    },
                    {
                        "provider_id": "custom-primary",
                        "display_name": "Custom Primary",
                        "base_url": f"http://127.0.0.1:{mock_port}/custom-primary/v1",
                        "default_model": "custom-model",
                        "models": ["custom-model"],
                        "requires_api_key": True,
                        "allow_insecure_http": True,
                        "allow_private_network": True,
                        "timeout_seconds": 1,
                    },
                    {
                        "provider_id": "custom-secondary",
                        "display_name": "Custom Secondary",
                        "base_url": f"http://127.0.0.1:{mock_port}/custom-secondary/v1",
                        "default_model": "custom-model",
                        "models": ["custom-model"],
                        "requires_api_key": True,
                        "allow_insecure_http": True,
                        "allow_private_network": True,
                        "timeout_seconds": 5,
                    },
                ]:
                    pr = client.post(
                        "/v1/admin/custom-providers",
                        json=prov_payload,
                        headers=admin_headers,
                    )
                    assert pr.status_code == 201, pr.text

                # Add deterministic pricing: 1,000,000 micro-USD / 1M input (1 micro-USD/token),
                # 2,000,000 micro-USD / 1M output (2 micro-USD/token)
                for prov, mod in [
                    ("local-ollama", "qwen3:8b"),
                    ("custom-primary", "custom-model"),
                    ("custom-secondary", "custom-model"),
                ]:
                    p_res = client.post(
                        "/v1/admin/pricing",
                        json={
                            "provider": prov,
                            "model_id": mod,
                            "input_price_per_million_micro_usd": 1_000_000,
                            "output_price_per_million_micro_usd": 2_000_000,
                            "source": "terminal-e2e",
                        },
                        headers=admin_headers,
                    )
                    assert p_res.status_code == 201

                # Create daily user budget
                budget_res = client.post(
                    "/v1/admin/budgets",
                    json={
                        "name": "E2E User Daily Cap",
                        "scope": "user",
                        "scope_id": user_id,
                        "period": "daily",
                        "limit_micro_usd": 100_000,
                    },
                    headers=admin_headers,
                )
                assert budget_res.status_code == 201
                budget_id = budget_res.json()["id"]

                # 2. Authenticate with key: GET /v1/models
                models_res = client.get("/v1/models", headers=auth_headers)
                assert models_res.status_code == 200
                models_data = models_res.json()["data"]
                assert any(
                    m["id"] == "qwen3:8b" and m["owned_by"] == "local-ollama" for m in models_data
                ), f"local-ollama qwen3:8b missing from /v1/models: {models_data}"
                summary["checks"]["auth_and_models"] = "PASS"

                # 3-10. Happy-path completion -> reserve -> dispatch -> normalize -> settle
                chat_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "local-ollama:qwen3:8b",
                        "messages": [{"role": "user", "content": "Hello live gateway"}],
                        "max_tokens": 100,
                    },
                    headers=auth_headers,
                )
                assert chat_res.status_code == 200, chat_res.text
                chat_body = chat_res.json()
                assert chat_body["sentinel"]["provider"] == "local-ollama"
                assert chat_body["sentinel"]["billing_certainty"] == "reconciled"
                # 100 prompt * 1 + 50 completion * 2 = 200 micro-USD
                assert chat_body["sentinel"]["reconciled_cost_micro_usd"] == 200
                reservation_id = chat_body["sentinel"]["reservation_id"]

                # Verify persisted SQLite usage_records & budget_reservations directly
                conn = sqlite3.connect(db_path)
                try:
                    res_row = conn.execute(
                        "SELECT status, settled_cost_micro_usd, effective_charged_micro_usd "
                        "FROM budget_reservations WHERE id = ?",
                        (reservation_id,),
                    ).fetchone()
                    assert res_row == ("settled", 200, 200), (
                        f"Unexpected reservation row: {res_row}"
                    )
                    usage_count = conn.execute(
                        "SELECT COUNT(*) FROM usage_records WHERE provider = 'local-ollama'"
                    ).fetchone()[0]
                    assert usage_count == 1
                finally:
                    conn.close()

                b_status = client.get(
                    f"/v1/admin/budgets/{budget_id}/status", headers=admin_headers
                ).json()
                assert b_status["committed_micro_usd"] == 200
                summary["checks"]["full_lifecycle_and_sqlite_settlement"] = "PASS"

                # Invalid API key rejected (401)
                bad_key_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "local-ollama:qwen3:8b",
                        "messages": [{"role": "user", "content": "bad"}],
                    },
                    headers={"Authorization": "Bearer sgw_live_invalid_key_000000"},
                )
                assert bad_key_res.status_code == 401
                summary["checks"]["invalid_key_rejected"] = "PASS"

                # Streaming works over real HTTP SSE and reconciles usage
                stream_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "local-ollama:qwen3:8b",
                        "messages": [{"role": "user", "content": "stream please"}],
                        "max_tokens": 100,
                        "stream": True,
                    },
                    headers=auth_headers,
                )
                assert stream_res.status_code == 200
                assert "Hello " in stream_res.text
                assert "Sentinel!" in stream_res.text
                assert "data: [DONE]" in stream_res.text
                # Stream usage: 20 * 1 + 10 * 2 = 40 micro-USD -> total committed = 240
                b_status2 = client.get(
                    f"/v1/admin/budgets/{budget_id}/status", headers=admin_headers
                ).json()
                assert b_status2["committed_micro_usd"] == 240
                summary["checks"]["streaming_and_settlement"] = "PASS"

                # Routing policy for fallback tests: custom-primary -> custom-secondary
                rp = client.post(
                    "/v1/admin/routing-policies",
                    json={
                        "alias": "resilient-custom",
                        "targets": [
                            {"provider": "custom-primary", "model_id": "custom-model"},
                            {"provider": "custom-secondary", "model_id": "custom-model"},
                        ],
                        "allow_fallback": True,
                        "max_retries_per_target": 0,
                    },
                    headers=admin_headers,
                )
                assert rp.status_code == 201

                # Eligible transient 429 triggers controlled fallback
                mock_state.primary_mode = "rate_limit"
                sec_before = mock_state.count("/custom-secondary/v1/chat/completions")
                fb_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "resilient-custom",
                        "messages": [{"role": "user", "content": "transient 429"}],
                        "max_tokens": 64,
                    },
                    headers=auth_headers,
                )
                assert fb_res.status_code == 200, fb_res.text
                assert fb_res.json()["sentinel"]["provider"] == "custom-secondary"
                assert fb_res.json()["sentinel"]["fallback_used"] is True
                assert mock_state.count("/custom-secondary/v1/chat/completions") == sec_before + 1
                summary["checks"]["transient_429_controlled_fallback"] = "PASS"

                # Auth 401 does NOT trigger fallback
                mock_state.primary_mode = "auth_error"
                sec_before_auth = mock_state.count("/custom-secondary/v1/chat/completions")
                auth_fail_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "resilient-custom",
                        "messages": [{"role": "user", "content": "auth 401"}],
                        "max_tokens": 64,
                    },
                    headers=auth_headers,
                )
                assert auth_fail_res.status_code == 502
                assert mock_state.count("/custom-secondary/v1/chat/completions") == sec_before_auth
                summary["checks"]["auth_401_no_fallback"] = "PASS"

                # Provider post-dispatch read timeout handled safely (504, held conservatively)
                mock_state.primary_mode = "timeout"
                to_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "custom-primary:custom-model",
                        "messages": [{"role": "user", "content": "trigger timeout"}],
                        "max_tokens": 64,
                    },
                    headers=auth_headers,
                )
                assert to_res.status_code == 504
                unknown_res = client.get(
                    "/v1/admin/reservations",
                    params={"status_filter": "unknown_outcome"},
                    headers=admin_headers,
                ).json()
                assert len(unknown_res) >= 1
                summary["checks"]["provider_timeout_conservative_hold"] = "PASS"
                mock_state.primary_mode = "ok"

                # Exhausted budget prevents dispatch (0 upstream calls)
                u_tight = client.post(
                    "/v1/admin/users", json={"name": "TightUser"}, headers=admin_headers
                ).json()["id"]
                k_tight_resp = client.post(
                    "/v1/admin/api-keys",
                    json={
                        "user_id": u_tight,
                        "name": "tight-key",
                        "rate_limit_rpm": 200,
                        "max_concurrency": 32,
                    },
                    headers=admin_headers,
                ).json()
                k_tight = k_tight_resp["api_key"]
                k_tight_id = k_tight_resp["metadata"]["id"]

                # Budget of 1 micro-USD cannot cover even 1 request (~210 micro-USD estimate)
                b_zero = client.post(
                    "/v1/admin/budgets",
                    json={
                        "name": "Exhausted Key Cap",
                        "scope": "api_key",
                        "scope_id": k_tight_id,
                        "period": "daily",
                        "limit_micro_usd": 1,
                    },
                    headers=admin_headers,
                )
                assert b_zero.status_code == 201
                calls_before_deny = mock_state.count("/ollama/v1/chat/completions")
                deny_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "local-ollama:qwen3:8b",
                        "messages": [{"role": "user", "content": "deny me"}],
                        "max_tokens": 100,
                    },
                    headers={"Authorization": f"Bearer {k_tight}"},
                )
                assert deny_res.status_code == 402
                assert mock_state.count("/ollama/v1/chat/completions") == calls_before_deny
                summary["checks"]["exhausted_budget_blocks_dispatch"] = "PASS"

                # Revoked key rejected (401)
                rev = client.post(f"/v1/admin/api-keys/{k_tight_id}/revoke", headers=admin_headers)
                assert rev.status_code == 200
                rev_res = client.post(
                    "/v1/chat/completions",
                    json={
                        "model": "local-ollama:qwen3:8b",
                        "messages": [{"role": "user", "content": "revoked"}],
                    },
                    headers={"Authorization": f"Bearer {k_tight}"},
                )
                assert rev_res.status_code == 401
                summary["checks"]["revoked_key_rejected"] = "PASS"

                # Concurrent requests cannot exceed admitted budget (16 parallel HTTP requests)
                u_conc = client.post(
                    "/v1/admin/users", json={"name": "ConcUser"}, headers=admin_headers
                ).json()["id"]
                k_conc_resp = client.post(
                    "/v1/admin/api-keys",
                    json={
                        "user_id": u_conc,
                        "name": "conc-key",
                        "rate_limit_rpm": 500,
                        "max_concurrency": 64,
                    },
                    headers=admin_headers,
                ).json()
                k_conc = k_conc_resp["api_key"]
                k_conc_id = k_conc_resp["metadata"]["id"]
                # Estimated cost per request with max_tokens=100 is ~220-260 micro-USD;
                # cap of 1,000 micro-USD admits at most 4 requests out of 16.
                conc_limit = 1_000
                b_conc_id = client.post(
                    "/v1/admin/budgets",
                    json={
                        "name": "Concurrency Cap",
                        "scope": "api_key",
                        "scope_id": k_conc_id,
                        "period": "daily",
                        "limit_micro_usd": conc_limit,
                    },
                    headers=admin_headers,
                ).json()["id"]

                ok_200, denied_402 = asyncio.run(
                    _run_concurrency_burst(gateway_url, k_conc, count=16)
                )
                b_conc_st = client.get(
                    f"/v1/admin/budgets/{b_conc_id}/status", headers=admin_headers
                ).json()
                assert ok_200 >= 1 and denied_402 >= 1
                assert b_conc_st["committed_micro_usd"] <= conc_limit
                summary["checks"]["concurrent_budget_race"] = {
                    "status": "PASS",
                    "admitted_200": ok_200,
                    "denied_402": denied_402,
                    "committed_micro_usd": b_conc_st["committed_micro_usd"],
                    "limit_micro_usd": conc_limit,
                }

                # Verify admin metrics & audit trail endpoints
                metrics = client.get("/v1/admin/metrics", headers=admin_headers)
                assert metrics.status_code == 200
                audits = client.get("/v1/admin/audit-events", headers=admin_headers)
                assert audits.status_code == 200 and len(audits.json()) >= 5
                summary["checks"]["admin_metrics_and_audit"] = "PASS"

                # All 6 provider adapters over real local TCP HTTP (+ Bedrock stub)
                six_providers = asyncio.run(
                    _verify_all_six_provider_adapters_over_real_http(mock_port)
                )
                summary["checks"]["all_six_providers_transport"] = six_providers

                # Verify no secrets in Uvicorn stdout/stderr
                assert key_id  # keep reference clean
        finally:
            proc.terminate()
            try:
                stdout_text, stderr_text = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout_text, stderr_text = proc.communicate(timeout=5)
            mock_server.shutdown()
            mock_server.server_close()

        combined_logs = stdout_text + stderr_text
        assert "custom-primary-secret-token" not in combined_logs
        assert "custom-secondary-secret-token" not in combined_logs
        assert admin_key not in combined_logs
        summary["checks"]["zero_secret_leakage_in_process_logs"] = "PASS"

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
