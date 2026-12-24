"""Regression tests for v0.2.1 database readiness, diagnostics, startup logs, and admin auth."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import OperationalError

from sentinel.config import Settings
from sentinel.core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    DatabaseUnavailableError,
)
from sentinel.infrastructure.database import (
    DatabaseManager,
    classify_operational_error,
    resolve_sqlite_path,
)
from sentinel.infrastructure.logging import configure_logging
from sentinel.main import create_app
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthService


def _parse_json_logs(output: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for line in output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def _alembic_config(db_url: str) -> Config:
    repo_root = Path(__file__).resolve().parent.parent.parent
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.mark.integration
def test_empty_and_partially_migrated_database_never_reports_ready(tmp_path: Path) -> None:
    # 1. Completely empty SQLite file (0 tables)
    empty_db = tmp_path / "empty.db"
    empty_url = f"sqlite:///{empty_db}"
    empty_settings = Settings(
        env="test",
        database_url=empty_url,
        admin_api_key="test-admin-key-ready-01",  # type: ignore[arg-type]
        log_level="WARNING",
    )
    with TestClient(create_app(empty_settings)) as client:
        readiness = client.app.state.db.inspect_readiness()  # type: ignore[union-attr]
        assert readiness.ready is False
        assert readiness.status == "schema_not_ready"
        assert "alembic_version" in readiness.missing_tables
        assert "gateway_users" in readiness.missing_tables

        res = client.get("/ready")
        assert res.status_code == 503
        body = res.json()
        assert body["status"] == "not_ready"
        assert body["checks"]["database"] == "schema_not_ready"
        assert "sqlite" not in res.text.lower()
        assert ".db" not in res.text.lower()
        assert "gateway_users" not in res.text

    # 2. Partially migrated database (stopped at 0005, missing 0006_custom_providers)
    partial_db = tmp_path / "partial.db"
    partial_url = f"sqlite:///{partial_db}"
    command.upgrade(_alembic_config(partial_url), "0005_routing_policies")
    partial_settings = Settings(env="test", database_url=partial_url, log_level="WARNING")
    db_partial = DatabaseManager(partial_settings)
    try:
        partial_state = db_partial.inspect_readiness()
        assert partial_state.ready is False
        assert partial_state.status == "schema_not_ready"
        assert "custom_providers" in partial_state.missing_tables
        assert db_partial.check_readiness() is False
    finally:
        db_partial.dispose()

    # 3. All tables present, but alembic_version row missing/outdated -> migrations_pending
    stale_db = tmp_path / "stale_revision.db"
    stale_url = f"sqlite:///{stale_db}"
    command.upgrade(_alembic_config(stale_url), "head")
    with closing(sqlite3.connect(stale_db)) as raw:
        raw.execute("UPDATE alembic_version SET version_num = '0005_routing_policies'")
        raw.commit()
    stale_settings = Settings(env="test", database_url=stale_url, log_level="WARNING")
    with TestClient(create_app(stale_settings)) as stale_client:
        stale_res = stale_client.get("/ready")
        assert stale_res.status_code == 503
        assert stale_res.json()["status"] == "not_ready"
        assert stale_res.json()["checks"]["database"] == "migrations_pending"
        assert "0005_routing_policies" not in stale_res.text


@pytest.mark.integration
def test_migrated_database_reports_ready(tmp_db_url: str) -> None:
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="test-admin-key-ready-02",  # type: ignore[arg-type]
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as client:
        readiness = client.app.state.db.inspect_readiness()  # type: ignore[union-attr]
        assert readiness.ready is True
        assert readiness.status == "ok"
        assert readiness.missing_tables == ()
        assert readiness.current_revisions == readiness.expected_revisions
        assert len(readiness.current_revisions) == 1

        res = client.get("/ready")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ready"
        assert body["checks"]["database"] == "ok"


@pytest.mark.integration
def test_missing_table_diagnostics_logged_and_sanitized_in_api_response(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty_db = tmp_path / "unmigrated_diag.db"
    empty_url = f"sqlite:///{empty_db}"
    admin_secret = "super-secret-admin-diag-key-999"
    settings = Settings(
        env="test",
        database_url=empty_url,
        admin_api_key=admin_secret,  # type: ignore[arg-type]
        log_level="INFO",
        log_format="json",
    )

    with TestClient(create_app(settings)) as client:
        capsys.readouterr()  # Clear startup logs before triggering missing-table request
        res = client.get("/v1/admin/users", headers={"X-Admin-Key": admin_secret})

    assert res.status_code == 503
    err = res.json()["error"]
    assert err["code"] == "database_unavailable"
    assert "migration" in err["message"].lower() or "schema" in err["message"].lower()
    # Public API response must NEVER leak table names, paths, SQL, or secrets
    assert "gateway_users" not in res.text
    assert "unmigrated_diag.db" not in res.text
    assert "sqlite" not in res.text.lower()
    assert admin_secret not in res.text

    captured = capsys.readouterr()
    events = _parse_json_logs(captured.out + captured.err)
    db_errors = [ev for ev in events if ev.get("event") == "database_operational_error"]
    assert len(db_errors) >= 1
    assert db_errors[0]["reason"] == "missing_schema"
    assert "no such table" in str(db_errors[0]["detail"]).lower()
    assert db_errors[0]["database_path"] == str(empty_db.resolve())
    assert admin_secret not in (captured.out + captured.err)


@pytest.mark.integration
def test_sqlite_lock_timeout_classified_distinctly_from_missing_schema(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "locked_diag.db"
    db_url = f"sqlite:///{db_file}"
    command.upgrade(_alembic_config(db_url), "head")

    settings = Settings(
        env="test",
        database_url=db_url,
        sqlite_busy_timeout_ms=100,
        log_level="INFO",
        log_format="json",
    )
    configure_logging(settings)
    db = DatabaseManager(settings)

    # Hold an external EXCLUSIVE write lock so immediate_transaction hits SQLite busy/locked timeout
    locker = sqlite3.connect(db_file, isolation_level=None)
    try:
        locker.execute("BEGIN EXCLUSIVE")
        capsys.readouterr()
        with pytest.raises(DatabaseUnavailableError) as exc_info, db.immediate_transaction():
            pass

        assert exc_info.value.reason == "lock_timeout"
        assert "lock timeout or unavailability" in exc_info.value.message.lower()
        assert "locked_diag.db" not in exc_info.value.message
    finally:
        locker.execute("ROLLBACK")
        locker.close()
        db.dispose()

    captured = capsys.readouterr()
    events = _parse_json_logs(captured.out + captured.err)
    db_errors = [ev for ev in events if ev.get("event") == "database_operational_error"]
    assert len(db_errors) >= 1
    assert db_errors[0]["reason"] == "lock_timeout"
    assert db_errors[0]["operation"] == "immediate_transaction"
    assert "locked" in str(db_errors[0]["detail"]).lower()


@pytest.mark.unit
def test_classify_operational_error_variants_and_sqlite_path_resolution(tmp_path: Path) -> None:
    missing_exc = OperationalError(
        "SELECT 1", {}, sqlite3.OperationalError("no such table: custom_providers")
    )
    locked_exc = OperationalError(
        "BEGIN IMMEDIATE", {}, sqlite3.OperationalError("database is locked")
    )
    readonly_exc = OperationalError(
        "INSERT", {}, sqlite3.OperationalError("attempt to write a readonly database")
    )
    generic_exc = OperationalError("SELECT 1", {}, sqlite3.OperationalError("disk I/O error"))

    assert classify_operational_error(missing_exc) == "missing_schema"
    assert classify_operational_error(locked_exc) == "lock_timeout"
    assert classify_operational_error(readonly_exc) == "file_unavailable"
    assert classify_operational_error(generic_exc) == "operational_error"

    target = tmp_path / "subdir" / "sentinel.db"
    assert resolve_sqlite_path(f"sqlite:///{target}") == str(target.resolve())
    assert resolve_sqlite_path(f"sqlite:///{target}?mode=rwc") == str(target.resolve())
    assert resolve_sqlite_path("sqlite:///:memory:") == ":memory:"


@pytest.mark.integration
def test_startup_logs_include_resolved_sqlite_path_and_readiness_without_secrets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "startup_obs.db"
    db_url = f"sqlite:///{db_file}"
    admin_secret = "startup-admin-secret-never-log-123"
    pepper_secret = "startup-pepper-secret-never-log-456"

    # Unmigrated startup logs warning + resolved path + ready=False
    settings = Settings(
        env="test",
        database_url=db_url,
        admin_api_key=admin_secret,  # type: ignore[arg-type]
        api_key_pepper=pepper_secret,  # type: ignore[arg-type]
        log_level="INFO",
        log_format="json",
    )
    capsys.readouterr()
    with TestClient(create_app(settings)):
        pass
    captured = capsys.readouterr()
    raw_output = captured.out + captured.err
    assert admin_secret not in raw_output
    assert pepper_secret not in raw_output

    events = _parse_json_logs(raw_output)
    starting = next(ev for ev in events if ev.get("event") == "gateway_starting")
    assert starting["database_path"] == str(db_file.resolve())
    assert starting["database_ready"] is False
    assert starting["database_status"] == "schema_not_ready"
    assert starting["missing_tables_count"] > 0
    assert starting["admin_auth_configured"] is True
    assert any(ev.get("event") == "gateway_database_not_ready" for ev in events)

    # After migrating, startup logs ready=True and current Alembic revision
    command.upgrade(_alembic_config(db_url), "head")
    capsys.readouterr()
    with TestClient(create_app(settings)):
        pass
    captured_migrated = capsys.readouterr()
    migrated_events = _parse_json_logs(captured_migrated.out + captured_migrated.err)
    starting_ok = next(ev for ev in migrated_events if ev.get("event") == "gateway_starting")
    assert starting_ok["database_path"] == str(db_file.resolve())
    assert starting_ok["database_ready"] is True
    assert starting_ok["database_status"] == "ok"
    assert starting_ok["missing_tables_count"] == 0
    assert starting_ok["alembic_revisions"] == starting_ok["expected_alembic_revisions"]
    assert not any(ev.get("event") == "gateway_database_not_ready" for ev in migrated_events)


@pytest.mark.security
def test_admin_key_whitespace_and_crlf_handling_and_config_validation(tmp_db_url: str) -> None:
    # Configured admin key with surrounding spaces and Windows CRLF is normalized safely
    settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="  win-admin-key-001\r\n",  # type: ignore[arg-type]
        log_level="WARNING",
    )
    assert settings.admin_api_key is not None
    assert settings.admin_api_key.get_secret_value() == "win-admin-key-001"

    db = DatabaseManager(settings)
    auth = AuthService(db, settings, AuditService(db))
    try:
        # Clean key, surrounding spaces, and CRLF all verify consistently
        auth.verify_admin_key("win-admin-key-001")
        auth.verify_admin_key("  win-admin-key-001  ")
        auth.verify_admin_key("win-admin-key-001\r\n")
        auth.verify_admin_key("\t win-admin-key-001 \r\n")

        # HTTP header with surrounding spaces succeeds
        with TestClient(create_app(settings)) as client:
            res = client.get("/v1/admin/users", headers={"X-Admin-Key": "  win-admin-key-001  "})
            assert res.status_code == 200
    finally:
        db.dispose()

    # Embedded line breaks in configured admin key are rejected at configuration time
    with pytest.raises(PydanticValidationError):
        Settings(
            env="test",
            database_url=tmp_db_url,
            admin_api_key="line1\nline2",  # type: ignore[arg-type]
        )


@pytest.mark.security
def test_invalid_empty_and_whitespace_admin_keys_fail_closed(tmp_db_url: str) -> None:
    # 1. Whitespace-only configured admin key is treated as unconfigured -> 403 fail closed
    unconfigured_settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="   \r\n\t  ",  # type: ignore[arg-type]
        log_level="WARNING",
    )
    assert unconfigured_settings.admin_api_key is None
    with TestClient(create_app(unconfigured_settings)) as client:
        for headers in ({}, {"X-Admin-Key": ""}, {"X-Admin-Key": "   "}):
            res = client.get("/v1/admin/users", headers=headers)
            assert res.status_code == 403
            assert res.json()["error"]["code"] == "authorization_denied"

    # 2. Configured valid key rejects None, empty, whitespace-only, embedded newline,
    # non-ASCII, and wrong keys with 401
    configured_settings = Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="valid-admin-secret-xyz",  # type: ignore[arg-type]
        log_level="WARNING",
    )
    db = DatabaseManager(configured_settings)
    auth = AuthService(db, configured_settings, AuditService(db))
    try:
        for bad_key in (
            None,
            "",
            "   ",
            "\r\n",
            "valid-admin-secret-xyz\nextra",
            "wrong-admin-secret",
            "valid-admin-secret-xy",
            "valid-admin-secret-xyz-extra",
            "clé-invalide-π",
        ):
            with pytest.raises(AuthenticationError, match="Invalid administrative credentials"):
                auth.verify_admin_key(bad_key)
    finally:
        db.dispose()

    with TestClient(create_app(configured_settings)) as client:
        for headers in ({}, {"X-Admin-Key": ""}, {"X-Admin-Key": "   "}, {"X-Admin-Key": "wrong"}):
            res = client.get("/v1/admin/users", headers=headers)
            assert res.status_code == 401
            assert res.json()["error"]["code"] == "authentication_failed"


@pytest.mark.security
def test_audit_write_failure_during_auth_denial_preserves_401_and_403(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Case A: Unmigrated database (missing audit_events table) + wrong/missing admin key
    # MUST return 401 (not 503 database_unavailable!)
    empty_db = tmp_path / "unmigrated_auth.db"
    empty_url = f"sqlite:///{empty_db}"
    configured_settings = Settings(
        env="test",
        database_url=empty_url,
        admin_api_key="configured-admin-secret-01",  # type: ignore[arg-type]
        log_level="INFO",
        log_format="json",
    )
    with TestClient(create_app(configured_settings)) as client:
        capsys.readouterr()
        res_invalid = client.get("/v1/admin/users", headers={"X-Admin-Key": "wrong-key"})
        assert res_invalid.status_code == 401
        assert res_invalid.json()["error"]["code"] == "authentication_failed"

        res_missing = client.get("/v1/admin/users")
        assert res_missing.status_code == 401
        assert res_missing.json()["error"]["code"] == "authentication_failed"

    captured = capsys.readouterr()
    events = _parse_json_logs(captured.out + captured.err)
    assert any(ev.get("event") == "auth_denial_audit_write_failed" for ev in events)

    # Case B: Unconfigured admin key + DB audit write failure MUST return 403 (not 503!)
    unconfigured_settings = Settings(
        env="test",
        database_url=empty_url,
        admin_api_key=None,
        log_level="WARNING",
    )
    with TestClient(create_app(unconfigured_settings)) as client:
        res_unconfigured = client.get("/v1/admin/users", headers={"X-Admin-Key": "anything"})
        assert res_unconfigured.status_code == 403
        assert res_unconfigured.json()["error"]["code"] == "authorization_denied"

    # Case C: Direct AuthService test with simulated lock_timeout on AuditService.record
    db = DatabaseManager(configured_settings)
    audit = AuditService(db)

    def _failing_audit(*_args: Any, **_kwargs: Any) -> str:
        raise DatabaseUnavailableError("simulated lock timeout", reason="lock_timeout")

    monkeypatch.setattr(audit, "record", _failing_audit)
    auth = AuthService(db, configured_settings, audit)
    try:
        with pytest.raises(AuthenticationError):
            auth.verify_admin_key("wrong-key", request_id="req_test_audit_fail")

        auth_unconfigured = AuthService(db, unconfigured_settings, audit)
        with pytest.raises(AuthorizationError):
            auth_unconfigured.verify_admin_key("any-key", request_id="req_test_audit_fail")
    finally:
        db.dispose()
