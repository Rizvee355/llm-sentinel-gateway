"""Integration tests for versioned pricing provenance, estimation, and usage reconciliation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from sentinel.config import Settings
from sentinel.core.exceptions import PricingUnavailableError
from sentinel.core.interfaces.providers import ChatMessage, NormalizedChatRequest
from sentinel.core.models import ProviderId, TokenUsage, UsageOutcome
from sentinel.infrastructure.database import DatabaseManager
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthService
from sentinel.modules.usage import UsageAndPricingService


@pytest.mark.integration
def test_unknown_pricing_never_treated_as_zero(tmp_db_url: str) -> None:
    db = DatabaseManager(Settings(env="test", database_url=tmp_db_url))
    usage_svc = UsageAndPricingService(db, AuditService(db))
    try:
        req = NormalizedChatRequest(
            model="gemini-2.5-flash",
            messages=(ChatMessage(role="user", content="hello"),),
            max_tokens=100,
        )
        with pytest.raises(PricingUnavailableError, match="never treated as zero"):
            usage_svc.estimate_request_cost(provider=ProviderId.GEMINI, request=req)
    finally:
        db.dispose()


@pytest.mark.integration
def test_versioned_pricing_preserves_historical_reconciliation_and_handles_missing_usage(
    tmp_db_url: str,
) -> None:
    settings = Settings(env="test", database_url=tmp_db_url)
    db = DatabaseManager(settings)
    audit = AuditService(db)
    auth = AuthService(db, settings, audit)
    usage_svc = UsageAndPricingService(db, audit)

    try:
        user = auth.create_user(name="PricingUser")
        key = auth.issue_api_key(user_id=user.id, name="pricing-key")

        # Register pricing v1: $1.00 / 1M input, $2.00 / 1M output
        v1 = usage_svc.register_pricing(
            provider=ProviderId.GEMINI,
            model_id="gemini-2.5-flash",
            input_price_per_million_micro_usd=1_000_000,
            output_price_per_million_micro_usd=2_000_000,
            source="https://ai.google.dev/pricing (test snapshot v1)",
        )
        assert v1.version == 1
        assert v1.is_active is True

        # Update to v2: $10.00 / 1M input, $20.00 / 1M output
        v2 = usage_svc.register_pricing(
            provider=ProviderId.GEMINI,
            model_id="gemini-2.5-flash",
            input_price_per_million_micro_usd=10_000_000,
            output_price_per_million_micro_usd=20_000_000,
            source="https://ai.google.dev/pricing (test snapshot v2)",
        )
        assert v2.version == 2
        assert usage_svc.get_active_pricing(ProviderId.GEMINI, "gemini-2.5-flash").id == v2.id

        # Reconciling an in-flight request locked to v1 MUST still use v1 rates!
        rec_v1 = usage_svc.reconcile_usage(
            pricing_version_id=v1.id,
            usage=TokenUsage(prompt_tokens=1_000, completion_tokens=500, total_tokens=1_500),
        )
        # 1000 * 1_000_000 / 1_000_000 = 1000 micro-USD + 500 * 2_000_000 / 1_000_000 = 1000 -> 2000
        assert rec_v1.billing_certainty == "reconciled"
        assert rec_v1.reconciled_cost_micro_usd == 2_000

        # Malformed/missing usage metadata MUST produce unknown certainty, NEVER 0 cost!
        rec_missing = usage_svc.reconcile_usage(
            pricing_version_id=v2.id,
            usage=TokenUsage(prompt_tokens=None, completion_tokens=None),
        )
        assert rec_missing.billing_certainty == "unknown"
        assert rec_missing.reconciled_cost_micro_usd is None

        # Idempotent usage ledger recording
        rec1 = usage_svc.record_usage(
            request_id="req_usage_1",
            idempotency_key="idem_usage_1",
            user_id=user.id,
            api_key_id=key.metadata.id,
            provider="gemini",
            model_id="gemini-2.5-flash",
            pricing_version_id=v1.id,
            outcome=UsageOutcome.COMPLETED,
            billing_certainty="reconciled",
            estimated_cost_micro_usd=5_000,
            reserved_cost_micro_usd=5_000,
            reported_prompt_tokens=1_000,
            reported_completion_tokens=500,
            reported_total_tokens=1_500,
            reconciled_cost_micro_usd=2_000,
            attempts_count=1,
        )
        rec2 = usage_svc.record_usage(
            request_id="req_usage_1",
            idempotency_key="idem_usage_1",
            user_id=user.id,
            api_key_id=key.metadata.id,
            provider="gemini",
            model_id="gemini-2.5-flash",
            pricing_version_id=v1.id,
            outcome=UsageOutcome.COMPLETED,
            billing_certainty="reconciled",
            reconciled_cost_micro_usd=2_000,
        )
        assert rec1.id == rec2.id
        assert len(usage_svc.list_usage(user_id=user.id)) == 1
    finally:
        db.dispose()


@pytest.mark.e2e
def test_admin_pricing_and_usage_endpoints(client: TestClient) -> None:
    headers = {"X-Admin-Key": "test-admin-secret-key-0000"}
    p_res = client.post(
        "/v1/admin/pricing",
        json={
            "provider": "gemini",
            "model_id": "gemini-2.5-flash",
            "input_price_per_million_micro_usd": 150_000,
            "output_price_per_million_micro_usd": 600_000,
            "source": "operator-test-fixture",
        },
        headers=headers,
    )
    assert p_res.status_code == 201
    assert p_res.json()["version"] == 1

    list_p = client.get("/v1/admin/pricing", headers=headers)
    assert list_p.status_code == 200
    assert len(list_p.json()) == 1

    list_u = client.get("/v1/admin/usage", headers=headers)
    assert list_u.status_code == 200
    assert list_u.json() == []
