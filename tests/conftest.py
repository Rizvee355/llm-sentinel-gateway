"""Shared pytest fixtures for LLM Sentinel Gateway."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from sentinel.config import Settings
from sentinel.main import create_app


def run_alembic_upgrade(db_url: str) -> None:
    """Apply all Alembic migrations to a clean SQLite database URL."""
    repo_root = Path(__file__).resolve().parent.parent
    alembic_cfg = Config(str(repo_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(repo_root / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")


@pytest.fixture()
def tmp_db_url(tmp_path: Path) -> str:
    db_file = tmp_path / "test_sentinel.db"
    url = f"sqlite:///{db_file}"
    run_alembic_upgrade(url)
    return url


@pytest.fixture()
def test_settings(tmp_db_url: str) -> Settings:
    return Settings(
        env="test",
        database_url=tmp_db_url,
        admin_api_key="test-admin-secret-key-0000",  # type: ignore[arg-type]
        api_key_pepper="test-pepper-secret-0000",  # type: ignore[arg-type]
        log_level="WARNING",
        log_format="json",
        log_prompt_content=False,
    )


@pytest.fixture()
def client(test_settings: Settings) -> Iterator[TestClient]:
    app = create_app(test_settings)
    with TestClient(app) as test_client:
        yield test_client
