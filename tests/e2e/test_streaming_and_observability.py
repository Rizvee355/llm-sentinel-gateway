"""End-to-end tests for SSE streaming, disconnect accounting, and operational observability."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from sentinel.config import Settings
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import (
    ChatMessage,
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedStreamChunk,
    ProviderHealthStatus,
)
from sentinel.core.models import (
    ModelCapabilities,
    ProviderId,
    ReservationStatus,
    TokenUsage,
    UsageOutcome,
)
from sentinel.main import create_app
from sentinel.modules.providers.gemini import GEMINI_BASE_URL, GeminiAdapter


def _bootstrap_streaming_app(tmp_db_url: str, monkeypatch: pytest.MonkeyPatch, adapters=None):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-stream-key")
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-stream-key",  # type: ignore[arg-type]
        api_key_pepper="pepper-stream-key",  # type: ignore[arg-type]
    )
    return create_app(settings, provider_adapters=adapters)


def _seed_user_key_and_pricing(client: TestClient) -> tuple[str, str, str]:
    admin = {"X-Admin-Key": "admin-stream-key"}
    user_id = client.post("/v1/admin/users", json={"name": "StreamUser"}, headers=admin).json()[
        "id"
    ]
    key_res = client.post(
        "/v1/admin/api-keys",
        json={"user_id": user_id, "name": "stream-key"},
        headers=admin,
    ).json()
    client.post(
        "/v1/admin/pricing",
        json={
            "provider": "gemini",
            "model_id": "gemini-2.5-flash",
            "input_price_per_million_micro_usd": 150_000,
            "output_price_per_million_micro_usd": 600_000,
            "source": "test-fixture",
        },
        headers=admin,
    )
    return user_id, key_res["metadata"]["id"], key_res["api_key"]


@pytest.mark.e2e
def test_sse_stream_reconciles_usage_and_updates_metrics(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bootstrap_streaming_app(tmp_db_url, monkeypatch)
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:streamGenerateContent?alt=sse"
    sse_payload = (
        'data: {"candidates":[{"content":{"parts":[{"text":"Stream "}]}}]}\n\n'
        'data: {"candidates":[{"content":{"parts":[{"text":"works!"}]},"finishReason":"STOP"}],'
        '"usageMetadata":{"promptTokenCount":100,"candidatesTokenCount":10,"totalTokenCount":110}}\n\n'
    )

    with TestClient(app) as client:
        _, _, raw_key = _seed_user_key_and_pricing(client)
        admin = {"X-Admin-Key": "admin-stream-key"}

        with respx.mock(assert_all_called=True) as mock_router:
            mock_router.post(endpoint).mock(
                return_value=httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=sse_payload.encode("utf-8"),
                )
            )
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-2.5-flash",
                    "messages": [{"role": "user", "content": "stream test"}],
                    "max_tokens": 64,
                    "stream": True,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )

        assert res.status_code == 200
        assert res.headers["content-type"].startswith("text/event-stream")
        assert res.headers["X-Sentinel-Provider"] == "gemini"

        data_lines = [line[6:] for line in res.text.splitlines() if line.startswith("data: ")]
        assert data_lines[-1] == "[DONE]"
        chunks = [json.loads(line) for line in data_lines[:-1]]
        combined = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        assert combined == "Stream works!"

        # Reservation must be settled to exact micro-USD (100*150k + 10*600k)/1M = 21
        reservations = client.get("/v1/admin/reservations", headers=admin).json()
        assert len(reservations) == 1
        assert reservations[0]["status"] == ReservationStatus.SETTLED.value
        assert reservations[0]["effective_charged_micro_usd"] == 21

        # Operational metrics reflect real request + 0 active streams
        metrics = client.get("/v1/admin/metrics", headers=admin).json()
        assert metrics["requests_by_provider_outcome"]["gemini:completed"] == 1
        assert metrics["active_streams"] == 0

        prom = client.get("/v1/admin/metrics/prometheus", headers=admin)
        assert prom.status_code == 200
        assert 'sentinel_requests_total{provider="gemini",outcome="completed"} 1' in prom.text


@pytest.mark.e2e
def test_sse_stream_without_usage_metadata_holds_reservation_conservatively(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bootstrap_streaming_app(tmp_db_url, monkeypatch)
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:streamGenerateContent?alt=sse"
    sse_no_usage = (
        'data: {"candidates":[{"content":{"parts":[{"text":"No usage!"}]},'
        '"finishReason":"STOP"}]}\n\n'
    )

    with TestClient(app) as client:
        _, _, raw_key = _seed_user_key_and_pricing(client)
        admin = {"X-Admin-Key": "admin-stream-key"}

        with respx.mock() as mock_router:
            mock_router.post(endpoint).mock(
                return_value=httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content=sse_no_usage.encode("utf-8"),
                )
            )
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-2.5-flash",
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 64,
                    "stream": True,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )

        assert res.status_code == 200
        reservations = client.get("/v1/admin/reservations", headers=admin).json()
        assert reservations[0]["status"] == ReservationStatus.UNKNOWN_OUTCOME.value
        assert reservations[0]["effective_charged_micro_usd"] > 0
        assert reservations[0]["settled_cost_micro_usd"] is None


@pytest.mark.e2e
async def test_stream_client_disconnect_closes_upstream_and_preserves_accounting(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream_closed = False

    class _DisconnectAwareAdapter(GeminiAdapter):
        async def generate(
            self,
            request: NormalizedChatRequest,
            credentials: ResolvedCredential,
            *,
            timeout_seconds: float,
        ) -> NormalizedChatResponse:
            raise AssertionError("generate should not be called")

        async def stream(
            self,
            request: NormalizedChatRequest,
            credentials: ResolvedCredential,
            *,
            timeout_seconds: float,
        ) -> AsyncIterator[NormalizedStreamChunk]:
            nonlocal upstream_closed
            try:
                yield NormalizedStreamChunk(
                    id="chatcmpl-disc",
                    provider=ProviderId.GEMINI,
                    model=request.model,
                    delta_content="chunk-1",
                )
                yield NormalizedStreamChunk(
                    id="chatcmpl-disc",
                    provider=ProviderId.GEMINI,
                    model=request.model,
                    delta_content="chunk-2",
                )
                yield NormalizedStreamChunk(
                    id="chatcmpl-disc",
                    provider=ProviderId.GEMINI,
                    model=request.model,
                    delta_content="chunk-3",
                    finish_reason="stop",
                    usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
                    is_final=True,
                )
            finally:
                upstream_closed = True

        def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
            return super().get_model_metadata(model_id)

        def health_check(self) -> ProviderHealthStatus:
            return super().health_check()

    app = _bootstrap_streaming_app(tmp_db_url, monkeypatch, adapters=[_DisconnectAwareAdapter()])
    with TestClient(app) as client:
        _, key_id, raw_key = _seed_user_key_and_pricing(client)
        principal = app.state.auth_service.authenticate_client_key(raw_key)
        orchestrator = app.state.orchestrator

        active_stream = await orchestrator.prepare_chat_stream(
            request_id="req_disc_test",
            principal=principal,
            request=NormalizedChatRequest(
                model="gemini-2.5-flash",
                messages=(ChatMessage(role="user", content="disconnect test"),),
                max_tokens=128,
                stream=True,
            ),
        )

        # Simulate client disconnecting right after receiving first chunk
        calls = 0

        async def fake_is_disconnected() -> bool:
            nonlocal calls
            calls += 1
            return calls >= 1

        emitted = [
            frame
            async for frame in active_stream.iter_sse_events(is_disconnected=fake_is_disconnected)
        ]

        assert len(emitted) == 1
        assert upstream_closed is True
        assert app.state.metrics.snapshot()["active_streams"] == 0
        assert app.state.metrics.snapshot()["stream_disconnects_total"] == 1

        # Reservation held conservatively (NOT released to 0!)
        resv = app.state.budget_service.list_reservations(api_key_id=key_id)
        assert resv[0].status == ReservationStatus.UNKNOWN_OUTCOME.value
        assert resv[0].effective_charged_micro_usd > 0

        # Usage ledger records STREAM_DISCONNECTED
        usage = app.state.usage_service.list_usage(api_key_id=key_id)
        assert usage[0].outcome == UsageOutcome.STREAM_DISCONNECTED.value
        assert usage[0].billing_certainty == "unknown"


@pytest.mark.e2e
def test_stream_budget_denial_returns_402_json_before_opening_stream(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bootstrap_streaming_app(tmp_db_url, monkeypatch)
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:streamGenerateContent?alt=sse"

    with TestClient(app) as client:
        _, key_id, raw_key = _seed_user_key_and_pricing(client)
        admin = {"X-Admin-Key": "admin-stream-key"}
        client.post(
            "/v1/admin/budgets",
            json={
                "name": "Zero Stream Cap",
                "scope": "api_key",
                "scope_id": key_id,
                "period": "daily",
                "limit_micro_usd": 0,
            },
            headers=admin,
        )

        with respx.mock(assert_all_called=False) as mock_router:
            route = mock_router.post(endpoint).mock(return_value=httpx.Response(200))
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-2.5-flash",
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 64,
                    "stream": True,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )

        assert res.status_code == 402
        assert res.json()["error"]["code"] == "budget_exceeded"
        assert route.call_count == 0
