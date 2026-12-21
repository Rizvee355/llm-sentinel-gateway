"""End-to-end tests for OpenAI, Anthropic, and custom providers through the full gateway stack."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from sentinel.config import Settings
from sentinel.infrastructure.encryption.aes_gcm import generate_master_key_b64
from sentinel.infrastructure.logging import get_logger
from sentinel.main import create_app
from sentinel.modules.providers.anthropic import ANTHROPIC_BASE_URL
from sentinel.modules.providers.openai import OPENAI_BASE_URL


def _seed_key_and_budget(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    budget_limit: int = 5_000_000,
) -> tuple[str, str, str]:
    user_id = client.post(
        "/v1/admin/users", json={"name": "ExpansionUser"}, headers=admin_headers
    ).json()["id"]
    key_resp = client.post(
        "/v1/admin/api-keys",
        json={"user_id": user_id, "name": "exp-key"},
        headers=admin_headers,
    ).json()
    budget_resp = client.post(
        "/v1/admin/budgets",
        json={
            "name": "Expansion Daily Cap",
            "scope": "user",
            "scope_id": user_id,
            "period": "daily",
            "limit_micro_usd": budget_limit,
        },
        headers=admin_headers,
    )
    assert budget_resp.status_code == 201
    budget_id = budget_resp.json()["id"]
    return user_id, key_resp["api_key"], budget_id


@pytest.mark.e2e
def test_e2e_openai_and_anthropic_sync_streaming_fallback_and_discovery(
    tmp_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-proj-test-openai-key-1234567890abcdef")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-test-anthropic-key-1234567890")

    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-expansion-key",  # type: ignore[arg-type]
        api_key_pepper="pepper-expansion-key",  # type: ignore[arg-type]
    )
    app = create_app(settings)
    admin = {"X-Admin-Key": "admin-expansion-key"}

    with TestClient(app) as client:
        _, raw_key, budget_id = _seed_key_and_budget(client, admin)
        auth = {"Authorization": f"Bearer {raw_key}"}

        # Register equal pricing for OpenAI and Anthropic so fallback cost-increase guard passes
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
                        "source": "test",
                    },
                    headers=admin,
                ).status_code
                == 201
            )

        # Register cross-provider fallback routing policy: OpenAI -> Anthropic
        rp = client.post(
            "/v1/admin/routing-policies",
            json={
                "alias": "openai-to-anthropic",
                "targets": [
                    {"provider": "openai", "model_id": "gpt-4.1-mini"},
                    {"provider": "anthropic", "model_id": "claude-sonnet-4-20250514"},
                ],
                "allow_fallback": True,
                "max_retries_per_target": 0,
            },
            headers=admin,
        )
        assert rp.status_code == 201

        with respx.mock() as mock_router:
            # 1. OpenAI sync completion
            mock_router.post(f"{OPENAI_BASE_URL}/chat/completions").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "id": "chatcmpl-e2e-1",
                        "model": "gpt-4.1-mini",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "OpenAI E2E ok"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 20,
                            "completion_tokens": 10,
                            "total_tokens": 30,
                        },
                    },
                )
            )
            r1 = client.post(
                "/v1/chat/completions",
                json={
                    "model": "openai:gpt-4.1-mini",
                    "messages": [{"role": "user", "content": "Hello OpenAI"}],
                    "max_tokens": 64,
                },
                headers=auth,
            )
            assert r1.status_code == 200
            body1 = r1.json()
            assert body1["sentinel"]["provider"] == "openai"
            assert body1["choices"][0]["message"]["content"] == "OpenAI E2E ok"
            assert body1["usage"]["total_tokens"] == 30

            # 2. Anthropic SSE streaming completion with cache token accounting
            anthropic_sse = (
                "event: message_start\n"
                'data: {"type":"message_start","message":{"id":"msg_e2e_s1",'
                '"model":"claude-sonnet-4-20250514","usage":{"input_tokens":10,'
                '"cache_creation_input_tokens":5,"cache_read_input_tokens":3}}}\n\n'
                "event: content_block_delta\n"
                'data: {"type":"content_block_delta","index":0,'
                '"delta":{"type":"text_delta","text":"Claude "}}\n\n'
                "event: content_block_delta\n"
                'data: {"type":"content_block_delta","index":0,'
                '"delta":{"type":"text_delta","text":"stream ok"}}\n\n'
                "event: message_delta\n"
                'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
                '"usage":{"output_tokens":7}}\n\n'
                "event: message_stop\n"
                'data: {"type":"message_stop"}\n\n'
            )
            mock_router.post(f"{ANTHROPIC_BASE_URL}/messages").mock(
                return_value=httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=anthropic_sse.encode(),
                )
            )
            r2 = client.post(
                "/v1/chat/completions",
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "messages": [
                        {"role": "system", "content": "Be brief."},
                        {"role": "user", "content": "Say hi"},
                    ],
                    "max_tokens": 64,
                    "stream": True,
                },
                headers=auth,
            )
            assert r2.status_code == 200
            assert "Claude " in r2.text
            assert "stream ok" in r2.text
            assert "data: [DONE]" in r2.text

            # 3. Anthropic unsupported capability (response_format) rejected before dispatch
            r3 = client.post(
                "/v1/chat/completions",
                json={
                    "model": "anthropic:claude-sonnet-4-20250514",
                    "messages": [{"role": "user", "content": "JSON please"}],
                    "response_format": {"type": "json_object"},
                },
                headers=auth,
            )
            assert r3.status_code == 400
            assert r3.json()["error"]["code"] == "capability_unsupported"

            # 4. Controlled fallback: OpenAI 429 -> Anthropic succeeds
            mock_router.post(f"{OPENAI_BASE_URL}/chat/completions").mock(
                return_value=httpx.Response(
                    429,
                    json={"error": {"message": "rate limited", "type": "rate_limit_error"}},
                )
            )
            mock_router.post(f"{ANTHROPIC_BASE_URL}/messages").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "id": "msg_fb_1",
                        "model": "claude-sonnet-4-20250514",
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "Fallback Anthropic ok"}],
                        "usage": {"input_tokens": 12, "output_tokens": 8},
                    },
                )
            )
            r4 = client.post(
                "/v1/chat/completions",
                json={
                    "model": "openai-to-anthropic",
                    "messages": [{"role": "user", "content": "Trigger fallback"}],
                    "max_tokens": 64,
                },
                headers=auth,
            )
            assert r4.status_code == 200
            body4 = r4.json()
            assert body4["sentinel"]["provider"] == "anthropic"
            assert body4["sentinel"]["fallback_used"] is True
            assert body4["sentinel"]["billing_certainty"] == "reconciled"
            assert r4.headers["X-Sentinel-Provider"] == "anthropic"

            # 5. Auth 401 on OpenAI MUST NOT trigger fallback to Anthropic
            mock_router.post(f"{OPENAI_BASE_URL}/chat/completions").mock(
                return_value=httpx.Response(
                    401,
                    json={"error": {"message": "bad openai key", "type": "invalid_api_key"}},
                )
            )
            anthropic_route = mock_router.post(f"{ANTHROPIC_BASE_URL}/messages").mock(
                return_value=httpx.Response(500, json={"error": {"message": "must not call"}})
            )
            anthropic_calls_before = anthropic_route.call_count
            r5 = client.post(
                "/v1/chat/completions",
                json={
                    "model": "openai-to-anthropic",
                    "messages": [{"role": "user", "content": "No auth fallback"}],
                    "max_tokens": 64,
                },
                headers=auth,
            )
            assert r5.status_code == 502
            assert anthropic_route.call_count == anthropic_calls_before

            # 6. Admin model discovery endpoint for OpenAI
            mock_router.get(f"{OPENAI_BASE_URL}/models").mock(
                return_value=httpx.Response(
                    200,
                    json={"object": "list", "data": [{"id": "gpt-4.1-mini"}, {"id": "o4-mini"}]},
                )
            )
            disc = client.post("/v1/admin/providers/openai/discover-models", headers=admin)
            assert disc.status_code == 200
            assert "gpt-4.1-mini" in disc.json()["models"]

        # Verify settled usage and zero dangling reservations
        status = client.get(f"/v1/admin/budgets/{budget_id}/status", headers=admin).json()
        assert status["committed_micro_usd"] > 0
        assert status["remaining_micro_usd"] < 5_000_000
        active_res = client.get(
            "/v1/admin/reservations", params={"status_filter": "reserved"}, headers=admin
        ).json()
        assert active_res == []


@pytest.mark.security
def test_custom_provider_vault_key_capability_guards_and_secret_redaction(
    tmp_db_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Custom provider with vault-encrypted key, capability guards, and zero secret leaks."""
    captured_auth: list[str] = []
    secret_custom = "sk-proj-CustomVaultKeySecretValue9876543210"
    secret_anthropic = "sk-ant-api03-AnthropicSecretValue1234567890abcdef"

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            captured_auth.append(self.headers.get("Authorization", ""))
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            payload = {
                "id": "chatcmpl-vault-1",
                "model": "custom-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "Vault custom ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
            }
            body = json.dumps(payload).encode()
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
        key_v1 = generate_master_key_b64()
        settings = Settings(
            env="test",
            database_url=tmp_db_url,
            admin_api_key="admin-vault-custom",  # type: ignore[arg-type]
            api_key_pepper="pepper-vault-custom",  # type: ignore[arg-type]
            credential_mode="vault",
            vault_master_keys_json=json.dumps({"v1": key_v1}),  # type: ignore[arg-type]
            vault_active_key_version="v1",
            allow_local_http_providers=True,
            trusted_local_provider_hosts=["127.0.0.1"],
            log_level="INFO",
            log_format="json",
        )
        app = create_app(settings)
        admin = {"X-Admin-Key": "admin-vault-custom"}

        # Verify OpenAI and Anthropic secret patterns are redacted from structured logs
        log = get_logger("test.provider.redaction")
        log.info(
            "secret_probe",
            openai_key=secret_custom,
            anthropic_key=secret_anthropic,
            message=f"Leak attempt {secret_custom} and {secret_anthropic}",
        )
        captured = capsys.readouterr()
        assert secret_custom not in (captured.out + captured.err)
        assert secret_anthropic not in (captured.out + captured.err)

        with TestClient(app) as client:
            _, raw_key, _ = _seed_key_and_budget(client, admin)
            auth = {"Authorization": f"Bearer {raw_key}"}

            # Register custom provider with streaming & structured output explicitly disabled
            reg = client.post(
                "/v1/admin/custom-providers",
                json={
                    "provider_id": "my-custom-inference",
                    "display_name": "My Custom Inference",
                    "base_url": f"http://127.0.0.1:{port}/v1",
                    "default_model": "custom-model",
                    "requires_api_key": True,
                    "allow_insecure_http": True,
                    "allow_private_network": True,
                    "supports_streaming": False,
                    "supports_structured_output": False,
                    "supports_usage_reporting": True,
                },
                headers=admin,
            )
            assert reg.status_code == 201
            assert secret_custom not in reg.text

            # Store custom provider API key in AES-256-GCM vault
            store = client.post(
                "/v1/admin/credentials",
                json={"provider": "my-custom-inference", "api_key": secret_custom},
                headers=admin,
            )
            assert store.status_code == 201
            assert secret_custom not in store.text

            # Add pricing
            client.post(
                "/v1/admin/pricing",
                json={
                    "provider": "my-custom-inference",
                    "model_id": "custom-model",
                    "input_price_per_million_micro_usd": 100_000,
                    "output_price_per_million_micro_usd": 200_000,
                    "source": "test",
                },
                headers=admin,
            )

            # Streaming rejected cleanly before dispatch because supports_streaming=False
            bad_stream = client.post(
                "/v1/chat/completions",
                json={
                    "model": "my-custom-inference:custom-model",
                    "messages": [{"role": "user", "content": "stream?"}],
                    "stream": True,
                },
                headers=auth,
            )
            assert bad_stream.status_code == 400
            assert bad_stream.json()["error"]["code"] == "capability_unsupported"
            assert len(captured_auth) == 0

            # Structured output rejected cleanly before dispatch
            bad_rf = client.post(
                "/v1/chat/completions",
                json={
                    "model": "my-custom-inference:custom-model",
                    "messages": [{"role": "user", "content": "json?"}],
                    "response_format": {"type": "json_object"},
                },
                headers=auth,
            )
            assert bad_rf.status_code == 400
            assert bad_rf.json()["error"]["code"] == "capability_unsupported"
            assert len(captured_auth) == 0

            # Sync request succeeds with vault-decrypted Authorization Bearer header
            ok = client.post(
                "/v1/chat/completions",
                json={
                    "model": "my-custom-inference:custom-model",
                    "messages": [{"role": "user", "content": "hello custom"}],
                    "max_tokens": 32,
                },
                headers=auth,
            )
            assert ok.status_code == 200
            assert ok.json()["choices"][0]["message"]["content"] == "Vault custom ok"
            assert captured_auth == [f"Bearer {secret_custom}"]
            assert secret_custom not in ok.text
    finally:
        server.shutdown()
        server.server_close()
