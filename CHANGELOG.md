# Changelog

All notable user-visible changes to LLM Sentinel Gateway are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [0.1.0] - 2026-12-21 (In Progress)

### Added
- Stage 1 repository foundation: Python 3.12+ modular monolith (`src/sentinel/`), `uv` lockfile, Ruff, Pyright, pytest, SQLite + SQLAlchemy 2.x (`BEGIN IMMEDIATE`, WAL, `foreign_keys=ON`), Alembic initial migration, structured JSON logging with strict secret and prompt redaction, `X-Request-ID` middleware, payload size ceiling, `/health` and `/ready` endpoints, hardened non-root Dockerfile & Docker Compose, GitHub Actions CI, and ADRs 001–003.
