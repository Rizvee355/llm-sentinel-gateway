"""Contract, SSRF security, and real local HTTP mock-server tests for custom providers."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sentinel.config import Settings
from sentinel.core.exceptions import (
    CapabilityUnsupportedError,
    ConflictError,
    PolicyDeniedError,
    ProviderError,
    ValidationError,
)
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ModelCapabilities, ReservationStatus
from sentinel.main import create_app
from sentinel.modules.providers.custom import CustomOpenAICompatibleAdapter, CustomProviderConfig
from sentinel.modules.providers.ssrf import (
    CustomEndpointPolicy,
    resolve_and_validate_custom_endpoint,
    validate_custom_headers,
)


class _MockServerState:
    def __init__(self) -> None:
        self.last_headers: dict[str, str] = {}
        self.last_body: dict[str, Any] = {}
        self.mode: str = "ok"  # ok | no_usage | redirect | slow | auth_error | stream_ok


@pytest.fixture()
def local_openai_mock_server() -> Iterator[tuple[str, int, _MockServerState]]:
    """Real loopback HTTP server exercising genuine httpx TCP transport and SSE parsing."""
    state = _MockServerState()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            state.last_headers = {k.lower(): v for k, v in self.headers.items()}
            if self.path == "/v1/models":
                body = json.dumps(
                    {"object": "list", "data": [{"id": "qwen3:8b"}, {"id": "llama3.2:3b"}]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            state.last_headers = {k.lower(): v for k, v in self.headers.items()}
            state.last_body = json.loads(raw.decode("utf-8"))

            if state.mode == "redirect":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                self.end_headers()
                return
            if state.mode == "auth_error":
                body = b'{"error":{"message":"invalid bearer token"}}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if state.mode == "slow":
                time.sleep(1.5)
                self.send_response(200)
                self.end_headers()
                return

            if state.last_body.get("stream") is True:
                sse = (
                    b'data: {"id":"chatcmpl-local-s1","choices":'
                    b'[{"delta":{"role":"assistant","content":"Local "}}]}\n\n'
                    b'data: {"id":"chatcmpl-local-s1","choices":'
                    b'[{"delta":{"content":"Qwen3!"},"finish_reason":"stop"}]}\n\n'
                    b'data: {"id":"chatcmpl-local-s1","choices":[],"usage":'
                    b'{"prompt_tokens":14,"completion_tokens":6,"total_tokens":20}}\n\n'
                    b"data: [DONE]\n\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)
                return

            resp_obj: dict[str, Any] = {
                "id": "chatcmpl-local-1",
                "object": "chat.completion",
                "model": state.last_body.get("model", "qwen3:8b"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Hello from local Ollama!"},
                        "finish_reason": "stop",
                    }
                ],
            }
            if state.mode != "no_usage":
                resp_obj["usage"] = {
                    "prompt_tokens": 22,
                    "completion_tokens": 8,
                    "total_tokens": 30,
                }
            body = json.dumps(resp_obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/v1", port, state
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.security
def test_ssrf_blocks_http_private_metadata_and_dns_rebinding_by_default() -> None:
    strict_policy = CustomEndpointPolicy()

    # 1. Plaintext HTTP blocked by default
    with pytest.raises(PolicyDeniedError, match="Plaintext HTTP"):
        resolve_and_validate_custom_endpoint(
            "http://localhost:11434/v1",
            policy=strict_policy,
            allow_insecure_http=True,
            allow_private_network=True,
        )

    # 2. Private IP & loopback blocked by default even over HTTPS
    with pytest.raises(PolicyDeniedError, match="private/loopback"):
        resolve_and_validate_custom_endpoint(
            "https://10.0.0.5:8443/v1",
            policy=strict_policy,
            allow_private_network=False,
        )

    # 3. Cloud metadata IP 169.254.169.254 ALWAYS blocked even with opt-ins enabled!
    permissive_local = CustomEndpointPolicy.from_raw(
        allow_local_http_providers=True,
        trusted_local_hosts=["169.254.169.254", "metadata.evil", "127.0.0.1"],
        trusted_private_cidrs=["169.254.0.0/16"],
    )
    with pytest.raises(PolicyDeniedError, match="metadata/link-local"):
        resolve_and_validate_custom_endpoint(
            "http://169.254.169.254/latest/meta-data",
            policy=permissive_local,
            allow_insecure_http=True,
            allow_private_network=True,
        )

    # 4. DNS resolving to internal metadata or private IP is blocked even for a domain name
    def fake_dns_private(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", 443))]

    with pytest.raises(PolicyDeniedError, match="private/loopback"):
        resolve_and_validate_custom_endpoint(
            "https://inference.example.com/v1",
            policy=strict_policy,
            resolver_fn=fake_dns_private,
        )

    # 5. DNS resolving to public IP returns IP-pinned target (defends against DNS rebinding)
    def fake_dns_public(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    validated = resolve_and_validate_custom_endpoint(
        "https://inference.example.com/v1",
        policy=strict_policy,
        resolver_fn=fake_dns_public,
    )
    assert validated.pinned_ip == "93.184.216.34"
    assert validated.host_header == "inference.example.com"
    assert validated.build_pinned_url("/chat/completions") == (
        "https://93.184.216.34/v1/chat/completions"
    )


@pytest.mark.security
def test_custom_header_validation_blocks_crlf_and_forbidden_headers() -> None:
    assert validate_custom_headers({"X-Custom-Tenant": "team-a"}) == {"X-Custom-Tenant": "team-a"}

    with pytest.raises(PolicyDeniedError, match="restricted"):
        validate_custom_headers({"Host": "internal.corp"})

    with pytest.raises(PolicyDeniedError, match="restricted"):
        validate_custom_headers({"Authorization": "Bearer leaked"})

    with pytest.raises(ValidationError, match="control or newline"):
        validate_custom_headers({"X-Safe": "ok\r\nX-Injected: evil"})


@pytest.mark.contract
async def test_custom_provider_real_http_transport_streaming_discovery_redirect_and_timeout(
    local_openai_mock_server: tuple[str, int, _MockServerState],
) -> None:
    base_url, _port, state = local_openai_mock_server
    policy = CustomEndpointPolicy.from_raw(
        allow_local_http_providers=True,
        trusted_local_hosts=["127.0.0.1", "localhost"],
    )
    caps = ModelCapabilities(
        provider="local-ollama",
        model_id="qwen3:8b",
        supports_streaming=True,
        supports_tools=False,
        supports_structured_output=False,
        supports_model_discovery=True,
    )
    cfg = CustomProviderConfig(
        provider_id="local-ollama",
        display_name="Local Ollama",
        base_url=base_url,
        default_model="qwen3:8b",
        models=(caps,),
        custom_headers={"X-Custom-Client": "sentinel-local"},
        attribution={"app_name": "sentinel-gateway"},
        timeout_seconds=0.5,
        requires_api_key=False,
        allow_insecure_http=True,
        allow_private_network=True,
        enabled=True,
    )
    adapter = CustomOpenAICompatibleAdapter(cfg, endpoint_policy=policy)
    no_key_cred = ResolvedCredential(provider="local-ollama", source="none", api_key=None)

    # 1. Real HTTP GET /v1/models discovery
    discovered = await adapter.discover_models(no_key_cred, timeout_seconds=5.0)
    assert discovered == ["llama3.2:3b", "qwen3:8b"]

    # 2. Real HTTP POST /v1/chat/completions without API key + custom headers preserved
    req = NormalizedChatRequest(
        model="qwen3:8b",
        messages=(ChatMessage(role="user", content="Hi Ollama"),),
        max_tokens=128,
    )
    resp = await adapter.generate(req, no_key_cred, timeout_seconds=5.0)
    assert resp.provider == "local-ollama"
    assert resp.content == "Hello from local Ollama!"
    assert resp.usage.is_complete is True
    assert resp.usage.prompt_tokens == 22
    assert state.last_headers["x-custom-client"] == "sentinel-local"
    assert state.last_headers["x-title"] == "sentinel-gateway"
    assert "authorization" not in state.last_headers

    # 3. Real HTTP SSE streaming
    stream_req = NormalizedChatRequest(
        model="qwen3:8b",
        messages=(ChatMessage(role="user", content="Stream please"),),
        max_tokens=128,
        stream=True,
    )
    chunks = [c async for c in adapter.stream(stream_req, no_key_cred, timeout_seconds=5.0)]
    assert "".join(c.delta_content for c in chunks) == "Local Qwen3!"
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.total_tokens == 20

    # 4. Unsupported capability rejected before HTTP call
    with pytest.raises(CapabilityUnsupportedError, match="Structured output"):
        await adapter.generate(
            NormalizedChatRequest(
                model="qwen3:8b",
                messages=(ChatMessage(role="user", content="json"),),
                max_tokens=64,
                response_format={"type": "json_object"},
            ),
            no_key_cred,
            timeout_seconds=5.0,
        )

    # 5. Real HTTP 302 redirect blocked with PolicyDeniedError
    state.mode = "redirect"
    with pytest.raises(PolicyDeniedError, match="redirect"):
        await adapter.generate(req, no_key_cred, timeout_seconds=5.0)

    # 6. Real HTTP read timeout -> dispatch_confirmed=True, no fallback
    state.mode = "slow"
    with pytest.raises(ProviderError) as timeout_exc:
        await adapter.generate(req, no_key_cred, timeout_seconds=0.3)
    assert timeout_exc.value.dispatch_confirmed is True
    assert timeout_exc.value.fallback_eligible is False


@pytest.mark.e2e
def test_custom_provider_e2e_admin_registration_missing_usage_and_budget_hold(
    tmp_db_url: str,
    local_openai_mock_server: tuple[str, int, _MockServerState],
) -> None:
    base_url, _port, state = local_openai_mock_server
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-custom-e2e-key",  # type: ignore[arg-type]
        api_key_pepper="pepper-custom-e2e",  # type: ignore[arg-type]
        allow_local_http_providers=True,
        trusted_local_provider_hosts=["127.0.0.1", "localhost"],
    )
    app = create_app(settings)

    with TestClient(app) as client:
        admin = {"X-Admin-Key": "admin-custom-e2e-key"}

        # Built-in provider ID collision rejected (409)
        bad_reg = client.post(
            "/v1/admin/custom-providers",
            json={
                "provider_id": "openai",
                "display_name": "Fake OpenAI",
                "base_url": base_url,
                "default_model": "gpt-4o",
                "allow_insecure_http": True,
                "allow_private_network": True,
            },
            headers=admin,
        )
        assert bad_reg.status_code == 409

        # Register local-ollama serving qwen3:8b (no API key required)
        reg = client.post(
            "/v1/admin/custom-providers",
            json={
                "provider_id": "local-ollama",
                "display_name": "Local Ollama",
                "base_url": base_url,
                "default_model": "qwen3:8b",
                "requires_api_key": False,
                "allow_insecure_http": True,
                "allow_private_network": True,
                "supports_streaming": True,
                "supports_model_discovery": True,
            },
            headers=admin,
        )
        assert reg.status_code == 201

        # Discover models via admin API against real mock server
        disc = client.post(
            "/v1/admin/providers/local-ollama/discover-models",
            headers=admin,
        )
        assert disc.status_code == 200
        assert "qwen3:8b" in disc.json()["models"]

        # Create user, key, pricing, and send chat completion with missing usage metadata
        uid = client.post("/v1/admin/users", json={"name": "LocalDev"}, headers=admin).json()["id"]
        raw_key = client.post(
            "/v1/admin/api-keys", json={"user_id": uid, "name": "dev-key"}, headers=admin
        ).json()["api_key"]
        client.post(
            "/v1/admin/pricing",
            json={
                "provider": "local-ollama",
                "model_id": "qwen3:8b",
                "input_price_per_million_micro_usd": 50_000,
                "output_price_per_million_micro_usd": 100_000,
                "source": "internal-gpu-cost-allocation",
            },
            headers=admin,
        )

        # Missing usage metadata -> response succeeds, reservation conservatively held!
        state.mode = "no_usage"
        res = client.post(
            "/v1/chat/completions",
            json={
                "model": "qwen3:8b",
                "messages": [{"role": "user", "content": "hello local"}],
                "max_tokens": 64,
            },
            headers={"Authorization": f"Bearer {raw_key}"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["choices"][0]["message"]["content"] == "Hello from local Ollama!"
        assert body["sentinel"]["provider"] == "local-ollama"
        assert body["sentinel"]["billing_certainty"] == "unknown"
        assert body["sentinel"]["reconciled_cost_micro_usd"] is None

        reservations = client.get("/v1/admin/reservations", headers=admin).json()
        assert reservations[0]["status"] == ReservationStatus.UNKNOWN_OUTCOME.value
        assert reservations[0]["effective_charged_micro_usd"] > 0

        # Ensure ConflictError import is exercised cleanly in typing
        assert issubclass(ConflictError, Exception)
