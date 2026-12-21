# Implementation Status — LLM Sentinel Gateway

This document tracks verified stage progress, exact test commands, known limitations, and unverified external integrations.

## Frozen Architectural Decisions
- Modular monolith in Python 3.12+ with FastAPI, Pydantic Settings, SQLAlchemy 2.x, Alembic.
- SQLite-first single-instance persistence (`BEGIN IMMEDIATE`, WAL, `busy_timeout`, `foreign_keys=ON`). No Redis in initial MVP.
- Dual credential model: `external` (default) + opt-in AES-256-GCM `vault` with external master keys.
- Providers: Gemini (1st), OpenRouter (2nd), AWS Bedrock (3rd).
- Fixed-precision integer micro-USD accounting (`1 USD = 1_000_000 micro-USD`).

## Stage Progress

| Stage | Scope | Status | Verification Evidence |
| --- | --- | --- | --- |
| Stage 0 | Environment & spec inspection | Complete | Notion spec read; clean local git repo initialized at `/home/antigravity/llm-sentinel-gateway` |
| Stage 1 | Repository foundation & CI | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -v` (7 passed) |
| Stage 2 | Authentication & credential vault | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -v` (12 passed) |
| Stage 3 | Provider abstraction & Gemini adapter | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (18 passed, 1 live skipped) |
| Stage 4 | Usage ledger & versioned pricing | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (21 passed, 1 live skipped) |
| Stage 5 | Budget policies & atomic reservations | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (24 passed; 24-thread race + SQLite lock fail-closed verified) |
| Stage 6 | Rate limiting & admission controls | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (26 passed) |
| Stage 7 | Deterministic routing & safe fallback | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (30 passed) |
| Stage 8 | OpenRouter & AWS Bedrock adapters | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (36 passed, 3 live skipped) |
| Stage 9 | SSE streaming & operational visibility | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (40 passed, 3 live skipped) |
| Stage 10 | Security hardening & adversarial tests | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" --cov=sentinel` (45 passed, 84% cov), `uv run pip-audit --desc --skip-editable` (0 CVEs after patching cryptography 50.x & pytest 9.0.3+) |
| Stage 11 | Docs, Docker verification & release prep | In Progress | Writing complete documentation suite, running Docker build & startup verification, clean-clone check, and final audit |

## Unverified External Integrations (Live Credentials Required)
- Live Google Gemini API smoke test: **Not yet run** (requires maintainer's `GEMINI_API_KEY` and explicit approval).
- Live OpenRouter API smoke test: **Not yet run** (requires maintainer's `OPENROUTER_API_KEY` and explicit approval).
- Live AWS Bedrock smoke test: **Not yet run** (requires maintainer's IAM credentials and explicit approval).

## Deviations from Specification
- None.
