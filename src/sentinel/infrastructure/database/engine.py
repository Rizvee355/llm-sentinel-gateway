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
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from sentinel.config import Settings
from sentinel.core.exceptions import DatabaseUnavailableError


def _is_memory_sqlite(database_url: str) -> bool:
    return ":memory:" in database_url or database_url.endswith("mode=memory")


def _ensure_sqlite_parent_dir(database_url: str) -> None:
    if _is_memory_sqlite(database_url):
        return
    if database_url.startswith("sqlite:///"):
        raw_path = database_url.removeprefix("sqlite:///")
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
        except Exception:  # noqa: S110 - unavailable/locked DB fails closed on readiness
            pass

    return engine


class DatabaseManager:
    """Lifecycle wrapper around Engine and sessionmaker with safe transaction contexts."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.engine = create_db_engine(settings)
        self._session_factory = sessionmaker(
            bind=self.engine,
            class_=Session,
            autoflush=False,
            expire_on_commit=False,
        )

    @contextmanager
    def session(self) -> Generator[Session, None, None]:
        """Yield a standard read/write session with automatic rollback on error."""
        sess = self._session_factory()
        try:
            yield sess
            sess.commit()
        except OperationalError as exc:
            sess.rollback()
            raise DatabaseUnavailableError(
                "Database operation failed due to lock timeout or unavailability"
            ) from exc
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
            raise DatabaseUnavailableError(
                "Database write transaction failed due to lock timeout or unavailability"
            ) from exc
        except Exception:
            sess.rollback()
            raise
        finally:
            conn.info.pop("sqlite_begin_immediate", None)
            sess.close()
            conn.close()

    def check_readiness(self) -> bool:
        """Verify database reachability with a minimal read query."""
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return True
        except SQLAlchemyError:
            return False

    def dispose(self) -> None:
        self.engine.dispose()
