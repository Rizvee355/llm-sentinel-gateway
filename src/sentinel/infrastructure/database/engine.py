"""SQLite-first SQLAlchemy 2.x engine, session factory, and atomic transaction helpers.

This module enforces SQLite pragmas required for correctness in the single-instance MVP:
- ``PRAGMA foreign_keys = ON``
- ``PRAGMA busy_timeout = <configured ms>``
- ``PRAGMA journal_mode = WAL`` (for file-backed databases when enabled)
- Explicit transaction control (``isolation_level = None``) enabling ``BEGIN IMMEDIATE``
  write transactions so concurrent budget reservations serialize without lock-upgrade
  deadlocks.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, NoReturn

from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from sentinel.config import Settings
from sentinel.core.exceptions import DatabaseUnavailableError
from sentinel.infrastructure.database.base import Base
from sentinel.infrastructure.logging import get_logger, redact_string

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DatabaseReadiness:
    """Structured database connectivity, schema, and migration readiness status."""

    ready: bool
    status: str
    missing_tables: tuple[str, ...] = ()
    current_revisions: tuple[str, ...] = ()
    expected_revisions: tuple[str, ...] = ()


def _is_memory_sqlite(database_url: str) -> bool:
    return ":memory:" in database_url or "mode=memory" in database_url


def resolve_sqlite_path(database_url: str) -> str:
    """Resolve a non-secret display path for a SQLite database URL."""
    if _is_memory_sqlite(database_url):
        return ":memory:"
    if database_url.startswith("sqlite:///"):
        raw_path = database_url.removeprefix("sqlite:///").split("?", 1)[0]
        if not raw_path:
            return ":memory:"
        return str(Path(raw_path).expanduser().resolve())
    return "<unsupported-database-url>"


def classify_operational_error(exc: OperationalError) -> str:
    """Classify a SQLAlchemy OperationalError into a coarse operational reason."""
    orig_msg = str(getattr(exc, "orig", exc)).lower()
    if "no such table" in orig_msg or "no such column" in orig_msg:
        return "missing_schema"
    if (
        "database is locked" in orig_msg
        or "database table is locked" in orig_msg
        or "database schema is locked" in orig_msg
        or "busy" in orig_msg
    ):
        return "lock_timeout"
    if "unable to open database file" in orig_msg or "readonly database" in orig_msg:
        return "file_unavailable"
    return "operational_error"


def _sanitize_db_error_detail(exc: SQLAlchemyError) -> str:
    """Return a single-line, redacted summary of the underlying DBAPI exception."""
    raw = str(getattr(exc, "orig", exc))
    single_line = " ".join(raw.splitlines()).strip()
    return redact_string(single_line)[:300]


def _resolve_migrations_dir() -> Path | None:
    pkg_dir = Path(__file__).resolve().parents[2]
    bundled_migrations = pkg_dir / "_migrations"
    if bundled_migrations.is_dir():
        return bundled_migrations
    repo_migrations = pkg_dir.parent.parent / "migrations"
    if repo_migrations.is_dir():
        return repo_migrations
    return None


@lru_cache(maxsize=1)
def _get_expected_alembic_heads() -> tuple[str, ...]:
    migrations_dir = _resolve_migrations_dir()
    if migrations_dir is None:
        return ()
    script = ScriptDirectory(str(migrations_dir))
    return tuple(sorted(script.get_heads()))


def _get_required_schema_tables() -> frozenset[str]:
    # Ensure ORM models are imported so Base.metadata contains all required tables.
    from sentinel.infrastructure.database import models as _models  # noqa: F401

    return frozenset(Base.metadata.tables.keys()) | {"alembic_version"}


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    if _is_memory_sqlite(database_url):
        return
    if database_url.startswith("sqlite:///"):
        raw_path = database_url.removeprefix("sqlite:///").split("?", 1)[0]
        if raw_path:
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


def create_db_engine(settings: Settings) -> Engine:
    """Create a configured SQLAlchemy 2.x Engine for SQLite."""
    _ensure_sqlite_parent_dir(settings.database_url)
    is_memory = _is_memory_sqlite(settings.database_url)

    engine_kwargs: dict[str, Any] = {
        "future": True,
        "connect_args": {
            "check_same_thread": False,
            "timeout": settings.sqlite_busy_timeout_ms / 1000.0,
        },
        "poolclass": StaticPool if is_memory else NullPool,
    }

    engine = create_engine(settings.database_url, **engine_kwargs)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn: Any, _connection_record: Any) -> None:
        # Disable Python sqlite3 implicit transactions so SQLAlchemy emits explicit
        # BEGIN / BEGIN IMMEDIATE statements.
        dbapi_conn.isolation_level = None
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute(f"PRAGMA busy_timeout = {int(settings.sqlite_busy_timeout_ms)}")
            if not is_memory and settings.sqlite_wal_mode:
                cursor.execute("PRAGMA synchronous = NORMAL")
        finally:
            cursor.close()

    @event.listens_for(engine, "begin")
    def _on_begin(conn: Any) -> None:
        if conn.info.get("sqlite_begin_immediate"):
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            conn.exec_driver_sql("BEGIN")

    if not is_memory and settings.sqlite_wal_mode:
        # Persist WAL journal mode once in the SQLite file header outside any SQLAlchemy
        # transaction (SQLite forbids changing journal_mode inside BEGIN) rather than on
        # every NullPool connection open.
        try:
            raw_conn = engine.raw_connection()
            try:
                cur = raw_conn.cursor()
                try:
                    cur.execute("PRAGMA journal_mode = WAL")
                finally:
                    cur.close()
            finally:
                raw_conn.close()
        except Exception as exc:
            logger.warning(
                "sqlite_wal_init_failed",
                error_type=type(exc).__name__,
                detail=redact_string(" ".join(str(exc).splitlines()).strip())[:200],
                database_path=resolve_sqlite_path(settings.database_url),
            )

    return engine


class DatabaseManager:
    """Lifecycle wrapper around Engine and sessionmaker with safe transaction contexts."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._safe_database_path = resolve_sqlite_path(settings.database_url)
        self.engine = create_db_engine(settings)
        self._session_factory = sessionmaker(
            bind=self.engine,
            class_=Session,
            autoflush=False,
            expire_on_commit=False,
        )

    @property
    def safe_database_path(self) -> str:
        """Resolved non-secret SQLite path (or ':memory:') safe for operational logs."""
        return self._safe_database_path

    def _handle_operational_error(
        self,
        exc: OperationalError,
        *,
        operation: str,
    ) -> NoReturn:
        reason = classify_operational_error(exc)
        orig_exc = getattr(exc, "orig", exc)
        logger.error(
            "database_operational_error",
            operation=operation,
            reason=reason,
            error_type=type(orig_exc).__name__,
            detail=_sanitize_db_error_detail(exc),
            database_path=self._safe_database_path,
        )
        if reason == "missing_schema":
            raise DatabaseUnavailableError(
                "Database schema is not initialized or requires migration",
                reason=reason,
            ) from exc
        if operation == "immediate_transaction":
            raise DatabaseUnavailableError(
                "Database write transaction failed due to lock timeout or unavailability",
                reason=reason,
            ) from exc
        raise DatabaseUnavailableError(
            "Database operation failed due to lock timeout or unavailability",
            reason=reason,
        ) from exc

    @contextmanager
    def session(self) -> Generator[Session, None, None]:
        """Yield a standard read/write session with automatic rollback on error."""
        sess = self._session_factory()
        try:
            yield sess
            sess.commit()
        except OperationalError as exc:
            sess.rollback()
            self._handle_operational_error(exc, operation="session")
        except Exception:
            sess.rollback()
            raise
        finally:
            sess.close()

    @contextmanager
    def immediate_transaction(self) -> Generator[Session, None, None]:
        """Yield a session backed by a SQLite ``BEGIN IMMEDIATE`` transaction.

        Acquires SQLite's RESERVED write lock up front so concurrent budget
        check-and-reserve operations serialize cleanly up to ``busy_timeout`` without
        read-to-write lock upgrade deadlocks.
        """
        conn = self.engine.connect()
        conn.info["sqlite_begin_immediate"] = True
        sess = Session(bind=conn, autoflush=False, expire_on_commit=False)
        try:
            # Force transaction acquisition immediately before any reads
            sess.connection()
            yield sess
            sess.commit()
        except OperationalError as exc:
            sess.rollback()
            self._handle_operational_error(exc, operation="immediate_transaction")
        except Exception:
            sess.rollback()
            raise
        finally:
            conn.info.pop("sqlite_begin_immediate", None)
            sess.close()
            conn.close()

    def inspect_readiness(self) -> DatabaseReadiness:
        """Verify database connectivity, required schema tables, and Alembic migration state."""
        expected_revisions = _get_expected_alembic_heads()
        required_tables = _get_required_schema_tables()
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                existing_tables = set(inspect(conn).get_table_names())
                missing_tables = tuple(sorted(required_tables - existing_tables))
                if missing_tables:
                    return DatabaseReadiness(
                        ready=False,
                        status="schema_not_ready",
                        missing_tables=missing_tables,
                        expected_revisions=expected_revisions,
                    )

                rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
                current_revisions = tuple(
                    sorted(str(row[0]).strip() for row in rows if row and row[0])
                )
                if not current_revisions:
                    return DatabaseReadiness(
                        ready=False,
                        status="migrations_pending",
                        current_revisions=(),
                        expected_revisions=expected_revisions,
                    )
                if expected_revisions and set(current_revisions) != set(expected_revisions):
                    return DatabaseReadiness(
                        ready=False,
                        status="migrations_pending",
                        current_revisions=current_revisions,
                        expected_revisions=expected_revisions,
                    )
                return DatabaseReadiness(
                    ready=True,
                    status="ok",
                    current_revisions=current_revisions,
                    expected_revisions=expected_revisions,
                )
        except SQLAlchemyError as exc:
            logger.error(
                "database_readiness_check_failed",
                error_type=type(getattr(exc, "orig", exc)).__name__,
                detail=_sanitize_db_error_detail(exc),
                database_path=self._safe_database_path,
            )
            return DatabaseReadiness(
                ready=False,
                status="unavailable",
                expected_revisions=expected_revisions,
            )

    def check_readiness(self) -> bool:
        """Verify database reachability, required schema tables, and migration state."""
        return self.inspect_readiness().ready

    def dispose(self) -> None:
        self.engine.dispose()
