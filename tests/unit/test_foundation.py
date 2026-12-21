"""Unit and foundation tests for config, fixed-precision money, redaction, and health endpoints."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError as PydanticValidationError

from sentinel.config import Settings
from sentinel.core.models import compute_cost_micro_usd, format_micro_usd
from sentinel.infrastructure.logging.redaction import REDACTED, redact_string, redact_value


@pytest.mark.unit
def test_fixed_precision_micro_usd_arithmetic() -> None:
    # Exact boundary: 1M tokens at $0.15/1M (150_000 micro-USD) = 150_000 micro-USD ($0.150000)
    assert (
        compute_cost_micro_usd(
            input_tokens=1_000_000,
            output_tokens=0,
            input_price_per_million_micro_usd=150_000,
            output_price_per_million_micro_usd=600_000,
        )
        == 150_000
    )
    # Fractional micro-USD rounds UP conservatively (1 token at $0.075/1M -> 1 micro-USD)
    assert (
        compute_cost_micro_usd(
            input_tokens=1,
            output_tokens=0,
            input_price_per_million_micro_usd=75_000,
            output_price_per_million_micro_usd=300_000,
        )
        == 1
    )
    # Zero tokens -> zero cost
    assert (
        compute_cost_micro_usd(
            input_tokens=0,
            output_tokens=0,
            input_price_per_million_micro_usd=1_000_000,
            output_price_per_million_micro_usd=2_000_000,
        )
        == 0
    )
    assert format_micro_usd(1_234_567) == "1.234567"
    assert format_micro_usd(50) == "0.000050"


@pytest.mark.unit
def test_fixed_precision_rejects_negative_inputs() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        compute_cost_micro_usd(
            input_tokens=-1,
            output_tokens=10,
            input_price_per_million_micro_usd=100,
            output_price_per_million_micro_usd=100,
        )


@pytest.mark.unit
def test_settings_validation_rejects_non_sqlite_and_unsafe_vault_mode() -> None:
    with pytest.raises(PydanticValidationError):
        Settings(database_url="postgresql://user:pass@localhost/db")

    # Vault mode without master keys must fail closed (never downgrade to plaintext)
    with pytest.raises(PydanticValidationError):
        Settings(credential_mode="vault", vault_master_keys_json=None)

    with pytest.raises(PydanticValidationError):
        Settings(default_max_output_tokens=10_000, max_output_tokens_ceiling=4096)


@pytest.mark.unit
def test_log_redaction_scrubs_secrets_and_prompts() -> None:
    raw_event = {
        "authorization": "Bearer super-secret-jwt-value",
        "x-goog-api-key": "AIzaSyD-1234567890abcdefghijk",
        "api_key_id": "key_public_id_123",
        "messages": [{"role": "user", "content": "Confidential user prompt"}],
        "error": (
            "Upstream failed with key AIzaSyD-1234567890abcdefghijk and sgw_liveSecretToken99999"
        ),
        "prompt_tokens": 42,
    }
    sanitized = redact_value(raw_event, redact_prompts=True)
    assert sanitized["authorization"] == REDACTED
    assert sanitized["x-goog-api-key"] == REDACTED
    assert sanitized["api_key_id"] == "key_public_id_123"
    assert sanitized["prompt_tokens"] == 42
    assert sanitized["messages"] == "[REDACTED_PROMPT_CONTENT]"
    assert "AIzaSyD" not in sanitized["error"]
    assert "sgw_liveSecretToken" not in sanitized["error"]
    assert REDACTED in sanitized["error"]

    # Check OpenRouter and AWS key pattern redaction
    text = "Using sk-or-v1-abcdef1234567890abcdef and AKIAIOSFODNN7EXAMPLE"
    scrubbed = redact_string(text)
    assert "sk-or-v1-" not in scrubbed
    assert "AKIAIOSFODNN7EXAMPLE" not in scrubbed


@pytest.mark.e2e
def test_health_and_ready_endpoints_are_safe_and_include_request_id(client: TestClient) -> None:
    res = client.get("/health", headers={"X-Request-ID": "trace-health-01"})
    assert res.status_code == 200
    assert res.headers["X-Request-ID"] == "trace-health-01"
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    body = res.json()
    assert body["status"] == "ok"
    assert "sqlite" not in str(body).lower()

    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.headers["X-Request-ID"].startswith("req_")
    ready_body = ready.json()
    assert ready_body["status"] == "ready"
    assert ready_body["checks"]["database"] == "ok"
    # Ensure no raw DSN or file path is leaked
    assert "sqlite" not in str(ready_body).lower()
    assert ".db" not in str(ready_body).lower()


@pytest.mark.e2e
def test_payload_size_limit_enforced_by_middleware(tmp_db_url: str) -> None:
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        max_request_body_bytes=1024,
    )
    from sentinel.main import create_app

    with TestClient(create_app(settings)) as small_client:
        res = small_client.post(
            "/health",
            content=b"x" * 2048,
            headers={"Content-Type": "application/json"},
        )
        assert res.status_code == 413
        assert res.json()["error"]["code"] == "payload_too_large"
