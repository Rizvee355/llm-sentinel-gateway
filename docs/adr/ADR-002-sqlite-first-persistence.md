# ADR-002: SQLite-First Persistence with Atomic `BEGIN IMMEDIATE` Transactions

- **Status:** Accepted (Frozen)
- **Date:** 2026-12-21

## Context

Self-hosted developers need zero-dependency local startup (`uv sync` -> `alembic upgrade head` -> run) while still requiring strict transactional integrity for concurrent budget reservations, idempotent settlement, and audit logging.

## Decision

Use **SQLite** via **SQLAlchemy 2.x** and **Alembic** (with `render_as_batch=True`) as the initial persistence backend, operating strictly in **single-instance, single-worker mode** (`uvicorn --workers 1`).

Key database configuration invariants:
1. `PRAGMA foreign_keys = ON` on every connection.
2. `PRAGMA busy_timeout = <configured ms>` (default 5000ms).
3. `PRAGMA journal_mode = WAL` and `PRAGMA synchronous = NORMAL` for file-backed SQLite databases.
4. Explicit transaction control (`dbapi_conn.isolation_level = None`) with **`BEGIN IMMEDIATE`** for all budget reservation and settlement write transactions. Using `BEGIN IMMEDIATE` acquires SQLite's write lock up front, avoiding read-to-write lock upgrade deadlocks (`SQLITE_BUSY` ignoring `busy_timeout`) under concurrent requests.
5. Persistence logic is isolated behind `DatabaseManager` and repository/service boundaries so a future PostgreSQL implementation can be introduced via a dedicated ADR without rewriting domain logic.

## Alternatives Considered

- **PostgreSQL + Redis from day one:** Rejected because it requires external services for local quickstart and violates frozen scope.
- **Default SQLite `DEFERRED` transactions:** Rejected because concurrent budget checks reading before inserting trigger immediate `SQLITE_BUSY` failures instead of waiting cleanly on `busy_timeout`.

## Consequences

- Zero external database dependencies for local and Docker Compose deployment.
- Honest operational constraint: multi-worker or multi-instance horizontal scaling is **not supported** in this release. Do not run multiple gateway instances against the same SQLite file.
- Database portability to PostgreSQL is architecturally feasible via SQLAlchemy/Alembic, but PostgreSQL is **not claimed as tested or supported** in v0.1.0.
