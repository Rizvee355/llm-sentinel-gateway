#!/usr/bin/env sh
set -eu

# Run pending Alembic migrations before serving traffic
alembic upgrade head

# Single worker strictly required for SQLite-first single-instance MVP
exec uvicorn sentinel.main:create_app \
    --factory \
    --host "${SENTINEL_HOST:-0.0.0.0}" \
    --port "${SENTINEL_PORT:-8000}" \
    --workers 1 \
    --no-access-log
