"""Adversarial security, architectural boundary, and fail-closed hardening tests."""

from __future__ import annotations

import ast
import json
import sys
import tomllib
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import text

from sentinel.config import Settings
from sentinel.core.exceptions import VaultError
from sentinel.core.models import ProviderId
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.encryption.aes_gcm import (
    AesGcmVaultCipher,
    KeyRing,
    generate_master_key_b64,
)
from sentinel.infrastructure.logging import get_logger
from sentinel.infrastructure.observability.tracing import safe_span
from sentinel.main import create_app
from sentinel.modules.audit import AuditService
from sentinel.modules.credentials import VaultCredentialResolver
from sentinel.modules.providers.gemini import GEMINI_BASE_URL
from sentinel.modules.providers.openrouter import OPENROUTER_BASE_URL


@pytest.mark.security
def test_vault_aad_blocks_cross_row_ciphertext_substitution(tmp_db_url: str) -> None:
    """Copying valid AES-GCM ciphertext from Gemini row to OpenRouter row MUST fail AAD check."""
    key_v1 = generate_master_key_b64()
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        credential_mode="vault",
        vault_master_keys_json=json.dumps({"v1": key_v1}),  # type: ignore[arg-type]
        vault_active_key_version="v1",
    )
    db = DatabaseManager(settings)
    ring = KeyRing.from_json(json.dumps({"v1": key_v1}), active_version="v1")
    vault = VaultCredentialResolver(db=db, cipher=AesGcmVaultCipher(ring), audit=AuditService(db))

    try:
        vault.store_credential(provider=ProviderId.GEMINI, api_key="gemini-secret-xyz")
        vault.store_credential(provider=ProviderId.OPENROUTER, api_key="openrouter-secret-abc")

        # Attacker with SQLite write access copies Gemini ciphertext/nonce onto OpenRouter row
        with db.session() as session:
            gemini_row = session.execute(
                text(
                    "SELECT nonce_b64, ciphertext_b64 FROM provider_credentials "
                    "WHERE provider = 'gemini'"
                )
            ).one()
            session.execute(
                text(
                    "UPDATE provider_credentials "
                    "SET nonce_b64 = :nonce, ciphertext_b64 = :ct "
                    "WHERE provider = 'openrouter'"
                ),
                {"nonce": gemini_row[0], "ct": gemini_row[1]},
            )

        with pytest.raises(VaultError, match="integrity verification failed"):
            vault.resolve(ProviderId.OPENROUTER)
    finally:
        db.dispose()


@pytest.mark.security
def test_secrets_and_prompts_redacted_from_logs_traces_and_errors(
    tmp_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_gemini = "AIzaSyD-SecretTestKey1234567890ABCDEFG"
    secret_prompt = "TOP_SECRET_CUSTOMER_SSN_999_00_1234"
    monkeypatch.setenv("GEMINI_API_KEY", secret_gemini)

    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-redact-test-key",  # type: ignore[arg-type]
        api_key_pepper="pepper-redact-test-key",  # type: ignore[arg-type]
        log_level="INFO",
        log_format="json",
        log_prompt_content=False,
    )
    app = create_app(settings)

    # Verify structured log output scrubs secret patterns and prompt content
    log = get_logger("test.redaction")
    log.info(
        "adversarial_log_probe",
        authorization=f"Bearer {secret_gemini}",
        messages=[{"role": "user", "content": secret_prompt}],
        raw_error=f"Upstream failed using {secret_gemini}",
    )
    captured = capsys.readouterr()
    combined_logs = captured.out + captured.err
    assert secret_gemini not in combined_logs
    assert secret_prompt not in combined_logs

    # Verify OTEL safe_span strips secrets and prompt fields
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    with safe_span(
        "test.span",
        {
            "authorization": f"Bearer {secret_gemini}",
            "prompt": secret_prompt,
            "provider": "gemini",
        },
    ):
        pass
    spans = exporter.get_finished_spans()
    assert len(spans) >= 1
    attrs = dict(spans[-1].attributes or {})
    assert secret_gemini not in str(attrs)
    assert secret_prompt not in str(attrs)
    assert attrs.get("provider") == "gemini"

    # Verify API error response never leaks provider credentials
    with TestClient(app) as client:
        admin = {"X-Admin-Key": "admin-redact-test-key"}
        uid = client.post("/v1/admin/users", json={"name": "RedactUser"}, headers=admin).json()[
            "id"
        ]
        raw_key = client.post(
            "/v1/admin/api-keys", json={"user_id": uid, "name": "k"}, headers=admin
        ).json()["api_key"]
        client.post(
            "/v1/admin/pricing",
            json={
                "provider": "gemini",
                "model_id": "gemini-2.5-flash",
                "input_price_per_million_micro_usd": 100_000,
                "output_price_per_million_micro_usd": 200_000,
                "source": "test",
            },
            headers=admin,
        )
        endpoint = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"
        with respx.mock() as mock_router:
            mock_router.post(endpoint).mock(
                return_value=httpx.Response(401, json={"error": f"bad key {secret_gemini}"})
            )
            err_res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-2.5-flash",
                    "messages": [{"role": "user", "content": secret_prompt}],
                    "max_tokens": 32,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )
        assert err_res.status_code == 502
        assert secret_gemini not in err_res.text
        assert secret_prompt not in err_res.text
        assert raw_key not in err_res.text


@pytest.mark.security
def test_fallback_cannot_bypass_api_key_allowed_models_policy(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-openrouter-key")
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-policy-key",  # type: ignore[arg-type]
    )
    app = create_app(settings)
    gemini_url = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"
    openrouter_url = f"{OPENROUTER_BASE_URL}/chat/completions"

    with TestClient(app) as client:
        admin = {"X-Admin-Key": "admin-policy-key"}
        uid = client.post("/v1/admin/users", json={"name": "PolicyUser"}, headers=admin).json()[
            "id"
        ]
        # Key is ONLY allowed to call gemini-2.5-flash (explicitly NOT openrouter!)
        raw_key = client.post(
            "/v1/admin/api-keys",
            json={
                "user_id": uid,
                "name": "gemini-only-key",
                "allowed_models": ["gemini-2.5-flash"],
            },
            headers=admin,
        ).json()["api_key"]

        for provider, model in [
            ("gemini", "gemini-2.5-flash"),
            ("openrouter", "openai/gpt-4o-mini"),
        ]:
            client.post(
                "/v1/admin/pricing",
                json={
                    "provider": provider,
                    "model_id": model,
                    "input_price_per_million_micro_usd": 100_000,
                    "output_price_per_million_micro_usd": 200_000,
                    "source": "test",
                },
                headers=admin,
            )

        # Routing policy on alias "gemini-2.5-flash" falls back to openrouter
        client.post(
            "/v1/admin/routing-policies",
            json={
                "alias": "gemini-2.5-flash",
                "targets": [
                    {"provider": "gemini", "model_id": "gemini-2.5-flash"},
                    {"provider": "openrouter", "model_id": "openai/gpt-4o-mini"},
                ],
                "allow_fallback": True,
                "max_retries_per_target": 0,
            },
            headers=admin,
        )

        # Even if Gemini returns 429, fallback to OpenRouter MUST be allowed only if key allows it;
        # wait: requested_model == "gemini-2.5-flash" is in allowed_models; let's test an alias
        # where allowed_models ONLY allows "gemini:gemini-2.5-flash" so fallback target is blocked!
        strict_key = client.post(
            "/v1/admin/api-keys",
            json={
                "user_id": uid,
                "name": "strict-provider-key",
                "allowed_models": ["gemini:gemini-2.5-flash"],
            },
            headers=admin,
        ).json()["api_key"]
        client.post(
            "/v1/admin/routing-policies",
            json={
                "alias": "auto-chat",
                "targets": [
                    {"provider": "gemini", "model_id": "gemini-2.5-flash"},
                    {"provider": "openrouter", "model_id": "openai/gpt-4o-mini"},
                ],
                "allow_fallback": True,
                "max_retries_per_target": 0,
            },
            headers=admin,
        )

        with respx.mock(assert_all_called=False) as mock_router:
            mock_router.post(gemini_url).mock(return_value=httpx.Response(429))
            or_route = mock_router.post(openrouter_url).mock(return_value=httpx.Response(200))
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "auto-chat",
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 32,
                },
                headers={"Authorization": f"Bearer {strict_key}"},
            )
        assert res.status_code == 403
        assert res.json()["error"]["code"] == "model_not_allowed"
        assert or_route.call_count == 0
        assert raw_key.startswith("sgw_")


@pytest.mark.security
def test_database_unavailable_fails_closed_for_readiness_and_billable_requests(
    tmp_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="admin-db-down-key",  # type: ignore[arg-type]
        sqlite_busy_timeout_ms=100,
    )
    app = create_app(settings)
    gemini_url = f"{GEMINI_BASE_URL}/models/gemini-2.5-flash:generateContent"

    with TestClient(app) as client:
        admin = {"X-Admin-Key": "admin-db-down-key"}
        uid = client.post("/v1/admin/users", json={"name": "DbUser"}, headers=admin).json()["id"]
        raw_key = client.post(
            "/v1/admin/api-keys", json={"user_id": uid, "name": "k"}, headers=admin
        ).json()["api_key"]
        client.post(
            "/v1/admin/pricing",
            json={
                "provider": "gemini",
                "model_id": "gemini-2.5-flash",
                "input_price_per_million_micro_usd": 100_000,
                "output_price_per_million_micro_usd": 200_000,
                "source": "test",
            },
            headers=admin,
        )

        # Simulate DB failure on readiness & budget verification
        monkeypatch.setattr(app.state.db, "check_readiness", lambda: False)
        ready_res = client.get("/ready")
        assert ready_res.status_code == 503
        assert ready_res.json()["status"] == "not_ready"
        assert "sqlite" not in ready_res.text.lower()

        from sentinel.core.exceptions import DatabaseUnavailableError

        def _broken_tx():
            raise DatabaseUnavailableError("simulated db outage")

        monkeypatch.setattr(app.state.db, "immediate_transaction", _broken_tx)
        with respx.mock(assert_all_called=False) as mock_router:
            g_route = mock_router.post(gemini_url).mock(return_value=httpx.Response(200))
            res = client.post(
                "/v1/chat/completions",
                json={
                    "model": "gemini-2.5-flash",
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 32,
                },
                headers={"Authorization": f"Bearer {raw_key}"},
            )
        assert res.status_code == 503
        assert res.json()["error"]["code"] == "budget_unverifiable"
        assert g_route.call_count == 0


@pytest.mark.unit
def test_no_redis_dependency_and_strict_core_module_boundaries() -> None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    deps = [d.lower() for d in pyproject["project"]["dependencies"]]
    assert not any("redis" in d for d in deps)
    assert "redis" not in sys.modules

    # Core domain layer must NEVER import FastAPI, SQLAlchemy, httpx, or boto3
    forbidden = {"fastapi", "starlette", "sqlalchemy", "alembic", "httpx", "boto3", "botocore"}
    core_dir = repo_root / "src" / "sentinel" / "core"
    for py_file in core_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top not in forbidden, f"{py_file} illegally imports {top}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top not in forbidden, f"{py_file} illegally imports from {top}"
