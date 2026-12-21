"""End-to-end tests for deterministic routing, safe fallback, budgets, and inference."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from sentinel.config import Settings
from sentinel.core.exceptions import ErrorCategory, ProviderError
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.interfaces.providers import (
    NormalizedChatRequest,
    NormalizedChatResponse,
    NormalizedStreamChunk,
    ProviderHealthStatus,
)
from sentinel.core.models import ModelCapabilities, ProviderId, ReservationStatus, TokenUsage
from sentinel.main import create_app
from sentinel.modules.providers.gemini import GEMINI_BASE_URL, GeminiAdapter


class FakeSecondaryAdapter:
    """Controlled test double for fallback eligibility, cost ceilings, and call counting."""

    def __init__(self, provider_id: ProviderId = ProviderId.OPENROUTER) -> None:
        self._provider_id = provider_id
        self.calls: int = 0
        self.next_error: ProviderError | None = None
        self.usage_override: TokenUsage | None = None

    @property
    def provider_id(self) -> ProviderId:
        return self._provider_id

    def get_model_metadata(self, model_id: str) -> ModelCapabilities | None:
        if model_id == "openai/gpt-4o-mini":
            return ModelCapabilities(
                provider=self._provider_id,
                model_id=model_id,
                supports_streaming=True,
                max_output_tokens=8192,
            )
        return None

    def list_models(self) -> list[ModelCapabilities]:
        caps = self.get_model_metadata("openai/gpt-4o-mini")
        return [caps] if caps else []

    def health_check(self) -> ProviderHealthStatus:
        return ProviderHealthStatus(provider=self._provider_id, configured=True, detail="test")

    def normalize_error(
        self, error: Exception, *, dispatch_confirmed: bool = False
    ) -> ProviderError:
        if isinstance(error, ProviderError):
            return error
        return ProviderError(
            str(error),
            provider=self._provider_id.value,
            category=ErrorCategory.PROVIDER_UNKNOWN,
            dispatch_confirmed=dispatch_confirmed,
        )

    def normalize_usage(self, raw_payload: dict[str, Any]) -> TokenUsage:
        return TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)

    async def generate(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> NormalizedChatResponse:
        self.calls += 1
        if self.next_error is not None:
            raise self.next_error
        usage = self.usage_override or TokenUsage(
            prompt_tokens=10, completion_tokens=5, total_tokens=15
        )
        return NormalizedChatResponse(
            id="chatcmpl-fallback-1",
            provider=self._provider_id,
            model=request.model,
            content="Response from fallback provider",
            finish_reason="stop",
            usage=usage,
            latency_ms=12,
        )

    async def stream(
        self,
        request: NormalizedChatRequest,
        credentials: ResolvedCredential,
        *,
        timeout_seconds: float,
    ) -> AsyncIterator[NormalizedStreamChunk]:
        yield NormalizedStreamChunk(
            id="chatcmpl-stream-1",
            provider=self._provider_id,
            model=request.model,
            delta_content="fallback",
            finish_reason="stop",
            usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            is_final=True,
        )


def _setup_gateway(
    tmp_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    secondary: FakeSecondaryAdapter | None = None,
):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-openrouter-key")
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-test-key",  # type: ignore[arg-type]
        api_key_pepper="pepper-test-key",  # type: ignore[arg-type]
    )
    adapters: list[Any] = [GeminiAdapter()]
    if secondary is not None:
        adapters.append(secondary)
    app = create_app(settings, provider_adapters=adapters)
    return app


def _bootstrap_user_key_and_pricing(
    client: TestClient,
    *,
    gemini_input_price: int = 150_000,
    gemini_output_price: int = 600_000,
    secondary_input_price: int = 150_000,
    secondary_output_price: int = 600_000,
    allowed_models: list[str] | None = None,
) -> tuple[str, str, str]:
    admin = {"X-Admin-Key": "admin-test-key"}
    user_id = client.post("/v1/admin/users", json={"name": "E2EUser"}, headers=admin).json()["id"]
    key_res = client.post(
        "/v1/admin/api-keys",
        json={"user_id": user_id, "name": "e2e-key", "allowed_models": allowed_models},
        headers=admin,
    ).json()
    raw_key = key_res["api_key"]
    key_id = key_res["metadata"]["id"]

    client.post(
        "/v1/admin/pricing",
        json={
            "provider": "gemini",
            "model_id": "gemini-2.5-flash",
            "input_price_per_million_micro_usd": gemini_input_price,
            "output_price_per_million_micro_usd": gemini_output_price,
            "source": "test-fixture",
        },
        headers=admin,
    )
    client.post(
        "/v1/admin/pricing",
        json={
            "provider": "openrouter",
            "model_id": "openai/gpt-4o-mini",
            "input_price_per_million_micro_usd": secondary_input_price,
            "output_price_per_million_micro_usd": secondary_output_price,
            "source": "test-fixture",
        },
        headers=admin,
    )
    return user_id, key_id, raw_key


@pytest.mark.e2e
def test_e2e_chat_completion_and_models_with_reconciliation(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _setup_gateway(tmp_db_url, monkeypatch)
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with TestClient(app) as client:
        _, _, raw_key = _bootstrap_user_key_and_pricing(client)
        headers = {"Authorization": f"Bearer {raw_key}"}

        models_res = client.get("/v1/models", headers=headers)
        assert models_res.status_code == 200
        model_ids = [m["id"] for m in models_res.json()["data"]]
        assert "gemini-2.5-flash" in model_ids

        with respx.mock(assert_all_called=True) as mock_router:
            mock_router.post(endpoint).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {
                                "content": {"role": "model", "parts": [{"text": "42"}]},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 20,
                            "totalTokenCount": 120,
                        },
                    },
                )
            )
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-2.5-flash",
                    "messages": [{"role": "user", "content": "What is 6 * 7?"}],
                    "max_tokens": 64,
                },
                headers=headers,
            )

        assert res.status_code == 200
        assert res.headers["X-Sentinel-Provider"] == "gemini"
        assert "X-RateLimit-Remaining" in res.headers
        body = res.json()
        assert body["choices"][0]["message"]["content"] == "42"
        assert body["usage"]["total_tokens"] == 120
        assert body["sentinel"]["billing_certainty"] == "reconciled"
        # 100*150_000 + 20*600_000 = 27_000_000 pico-USD -> 27 micro-USD
        assert body["sentinel"]["reconciled_cost_micro_usd"] == 27


@pytest.mark.e2e
def test_budget_denial_blocks_provider_dispatch_and_never_triggers_fallback(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    secondary = FakeSecondaryAdapter()
    app = _setup_gateway(tmp_db_url, monkeypatch, secondary=secondary)
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with TestClient(app) as client:
        _, key_id, raw_key = _bootstrap_user_key_and_pricing(client)
        admin = {"X-Admin-Key": "admin-test-key"}

        # Configure routing policy with fallback enabled
        client.post(
            "/v1/admin/routing-policies",
            json={
                "alias": "smart-chat",
                "targets": [
                    {"provider": "gemini", "model_id": "gemini-2.5-flash"},
                    {"provider": "openrouter", "model_id": "openai/gpt-4o-mini"},
                ],
                "allow_fallback": True,
                "max_retries_per_target": 1,
            },
            headers=admin,
        )

        # Tiny budget of 1 micro-USD -> must deny pre-dispatch!
        client.post(
            "/v1/admin/budgets",
            json={
                "name": "Tiny Cap",
                "scope": "api_key",
                "scope_id": key_id,
                "period": "daily",
                "limit_micro_usd": 1,
            },
            headers=admin,
        )

        with respx.mock(assert_all_called=False) as mock_router:
            gemini_route = mock_router.post(endpoint).mock(return_value=httpx.Response(200))
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "smart-chat",
                    "messages": [{"role": "user", "content": "Hello"}],
                    "max_tokens": 200,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )

        assert res.status_code == 402
        assert res.json()["error"]["code"] == "budget_exceeded"
        assert gemini_route.call_count == 0
        assert secondary.calls == 0


@pytest.mark.e2e
def test_auth_error_never_triggers_fallback_but_transient_429_does(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    secondary = FakeSecondaryAdapter()
    app = _setup_gateway(tmp_db_url, monkeypatch, secondary=secondary)
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with TestClient(app) as client:
        _, _, raw_key = _bootstrap_user_key_and_pricing(client)
        admin = {"X-Admin-Key": "admin-test-key"}
        client.post(
            "/v1/admin/routing-policies",
            json={
                "alias": "resilient-chat",
                "targets": [
                    {"provider": "gemini", "model_id": "gemini-2.5-flash"},
                    {"provider": "openrouter", "model_id": "openai/gpt-4o-mini"},
                ],
                "allow_fallback": True,
                "max_retries_per_target": 1,
            },
            headers=admin,
        )

        # 1. Upstream 401 auth error -> MUST NOT retry or fallback!
        with respx.mock() as mock_router:
            gemini_route = mock_router.post(endpoint).mock(
                return_value=httpx.Response(401, json={"error": "invalid api key"})
            )
            res_auth = client.post(
                "/v1/chat/completions",
                json={
                    "model": "resilient-chat",
                    "messages": [{"role": "user", "content": "Hello"}],
                    "max_tokens": 64,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )
        assert res_auth.status_code == 502
        assert gemini_route.call_count == 1
        assert secondary.calls == 0

        # 2. Upstream 429 transient rate limit -> bounded retry (2 calls) then fallback succeeds!
        with respx.mock() as mock_router:
            gemini_route = mock_router.post(endpoint).mock(
                return_value=httpx.Response(429, json={"error": "rate limited"})
            )
            res_ok = client.post(
                "/v1/chat/completions",
                json={
                    "model": "resilient-chat",
                    "messages": [{"role": "user", "content": "Hello"}],
                    "max_tokens": 64,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )
        assert res_ok.status_code == 200
        assert gemini_route.call_count == 2  # 1 initial + 1 bounded retry
        assert secondary.calls == 1
        assert res_ok.headers["X-Sentinel-Provider"] == "openrouter"
        assert res_ok.json()["sentinel"]["fallback_used"] is True


@pytest.mark.e2e
def test_fallback_blocked_when_cost_increases_or_post_dispatch_timeout(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    secondary = FakeSecondaryAdapter()
    app = _setup_gateway(tmp_db_url, monkeypatch, secondary=secondary)
    endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with TestClient(app) as client:
        # Secondary is 10x more expensive than primary -> fallback cost guard must block it!
        _, _, raw_key = _bootstrap_user_key_and_pricing(
            client,
            gemini_input_price=100_000,
            gemini_output_price=200_000,
            secondary_input_price=1_000_000,
            secondary_output_price=2_000_000,
        )
        admin = {"X-Admin-Key": "admin-test-key"}
        client.post(
            "/v1/admin/routing-policies",
            json={
                "alias": "cost-guarded",
                "targets": [
                    {"provider": "gemini", "model_id": "gemini-2.5-flash"},
                    {"provider": "openrouter", "model_id": "openai/gpt-4o-mini"},
                ],
                "allow_fallback": True,
                "allow_cost_increase_on_fallback": False,
                "max_retries_per_target": 0,
            },
            headers=admin,
        )

        with respx.mock() as mock_router:
            mock_router.post(endpoint).mock(return_value=httpx.Response(429))
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "cost-guarded",
                    "messages": [{"role": "user", "content": "Hello"}],
                    "max_tokens": 64,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )
        assert res.status_code == 429
        assert secondary.calls == 0

        # Post-dispatch ReadTimeout -> keeps unknown_outcome reservation hold and does NOT fallback!
        with respx.mock() as mock_router:
            mock_router.post(endpoint).mock(side_effect=httpx.ReadTimeout("upstream hung"))
            res_to = client.post(
                "/v1/chat/completions",
                json={
                    "model": "cost-guarded",
                    "messages": [{"role": "user", "content": "Hello"}],
                    "max_tokens": 64,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )
        assert res_to.status_code == 504
        assert secondary.calls == 0

        reservations = client.get(
            "/v1/admin/reservations",
            params={"status_filter": ReservationStatus.UNKNOWN_OUTCOME.value},
            headers=admin,
        ).json()
        assert len(reservations) == 1
        assert reservations[0]["effective_charged_micro_usd"] > 0
