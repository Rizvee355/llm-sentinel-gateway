"""Integration tests for Alembic migrations and SQLite WAL / pragma configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from sentinel.config import Settings
from sentinel.infrastructure.database import DatabaseManager


@pytest.mark.integration
def test_clean_database_migration_upgrade_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "migration_test.db"
    db_url = f"sqlite:///{db_file}"
    repo_root = Path(__file__).resolve().parent.parent.parent

    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")

    settings = Settings(env="test", database_url=db_url, sqlite_wal_mode=True)
    db = DatabaseManager(settings)
    try:
        assert db.check_readiness() is True
        insp = inspect(db.engine)
        tables = set(insp.get_table_names())
        expected_tables = {
            "alembic_version",
            "audit_events",
            "gateway_users",
            "gateway_api_keys",
            "provider_credentials",
            "pricing_versions",
            "usage_records",
            "budgets",
            "budget_reservations",
            "routing_policies",
            "custom_providers",
        }
        assert expected_tables.issubset(tables)

        # Verify SQLite safety pragmas are active
        with db.engine.connect() as conn:
            fk = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
            journal = conn.execute(text("PRAGMA journal_mode")).scalar_one()
            busy = conn.execute(text("PRAGMA busy_timeout")).scalar_one()
            assert fk == 1
            assert str(journal).lower() == "wal"
            assert busy == settings.sqlite_busy_timeout_ms
    finally:
        db.dispose()

    # Verify clean downgrade to base and re-upgrade
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
