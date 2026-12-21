# Implementation Status — LLM Sentinel Gateway

Last updated: 2026-12-21

This document records verified implementation progress, exact commands executed, observed results, known limitations, and pending external actions.

## Frozen Architectural Decisions Preserved
- Modular monolith in Python 3.12+ (`src/sentinel/`) with FastAPI, Pydantic Settings, SQLAlchemy 2.x, Alembic.
- SQLite-first single-instance persistence (`PRAGMA foreign_keys=ON`, `WAL`, `busy_timeout`, `BEGIN IMMEDIATE`). Zero Redis runtime dependency.
- Dual BYOK credential model: `external` (default) + opt-in AES-256-GCM `vault` with AAD binding, key versioning, and external master keys.
- Providers integrated in exact order: 1) Google Gemini, 2) OpenRouter, 3) AWS Bedrock.
- Fixed-precision integer micro-USD accounting (`1 USD = 1,000,000 micro-USD`) with conservative ceiling rounding.
- Apache-2.0 license, single-instance Docker + Docker Compose, GitHub Actions CI, no frontend/microservices/Kubernetes.

## Stage Progress & Evidence

| Stage | Scope | Status | Verification Evidence |
| --- | --- | --- | --- |
| Stage 0 | Environment & spec inspection | Complete | Canonical Notion spec read; clean local git repo initialized at `/home/antigravity/llm-sentinel-gateway` |
| Stage 1 | Repository foundation & CI | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -v` (7 passed) |
| Stage 2 | Authentication & credential vault | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -v` (12 passed) |
| Stage 3 | Provider abstraction & Gemini adapter | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (18 passed, 1 live skipped) |
| Stage 4 | Usage ledger & versioned pricing | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (21 passed, 1 live skipped) |
| Stage 5 | Budget policies & atomic reservations | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (24 passed; 24-thread concurrency race + SQLite lock fail-closed verified) |
| Stage 6 | Rate limiting & admission controls | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (26 passed) |
| Stage 7 | Deterministic routing & safe fallback | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (30 passed) |
| Stage 8 | OpenRouter & AWS Bedrock adapters | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (36 passed, 3 live skipped) |
| Stage 9 | SSE streaming & operational visibility | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" -v` (40 passed, 3 live skipped) |
| Stage 10 | Security hardening & adversarial tests | Complete | `uv run ruff check`, `uv run pyright` (0 errors), `uv run pytest -m "not live" --cov=sentinel` (45 passed, 84% cov), `uv run pip-audit --desc --skip-editable` (0 CVEs) |
| Stage 11 | Docs, Docker verification & release prep | Complete | Complete doc suite & examples written; Docker build + non-root `uid=10001` check + hardened `docker compose up --build -d` (`read_only: true`, `cap_drop: [ALL]`) verified against `/health`, `/ready`, and `/v1/admin/providers` |

## Defects Identified and Resolved During Build
1. **Alembic deprecation warning:** Added `path_separator = os` in `alembic.ini`.
2. **Vulnerability audit findings (`pip-audit`):** Initial pins resolved `cryptography==46.0.7` (PYSEC-2026-3552/3553/3554, GHSA-537c-gmf6-5ccf) and `pytest==8.4.2` (PYSEC-2026-1845). Upgraded to `cryptography>=50.0.0,<51.0.0`, `pytest>=9.0.3,<10.0.0`, and `pytest-asyncio>=1.0.0,<2.0.0`; re-verified `0` vulnerabilities.
3. **Over-broad log redaction on `credential_mode`:** Observed during live Docker container inspection (`"credential_mode": "[REDACTED]"`). Added non-secret key `"credential_mode"` to the explicit metadata allowlist in `src/sentinel/infrastructure/logging/redaction.py` while keeping all secret-bearing credential keys redacted; re-verified in Docker Compose logs (`"credential_mode": "external"`).

## Unverified External Integrations (Gate B — Maintainer Action Required)
Live provider calls were intentionally NOT executed during autonomous build to avoid unauthorized spend or credential handling:
- **Google Gemini live smoke test:** Pending (`SENTINEL_RUN_LIVE_TESTS=1 GEMINI_API_KEY=... uv run pytest -m live -k gemini -v`).
- **OpenRouter live smoke test:** Pending (`SENTINEL_RUN_LIVE_TESTS=1 OPENROUTER_API_KEY=... uv run pytest -m live -k openrouter -v`).
- **AWS Bedrock live smoke test:** Pending (`SENTINEL_RUN_LIVE_TESTS=1 SENTINEL_LIVE_BEDROCK=1 AWS_REGION=... uv run pytest -m live -k bedrock -v`).

## Pending Human-in-the-Loop Release Actions (Gates B, C, E, F)
- **Gate B:** Run at least one live provider smoke test with personal credentials and inspect logs for zero leakage.
- **Gate C:** Review `docs/security/CREDENTIAL_VAULT_GUIDE.md` before activating optional vault mode in any real environment.
- **Gate E:** Review complete git diff, create/select public GitHub repository `llm-sentinel-gateway`, tag `v0.1.0`, and push when ready.
- **Gate F:** Review `THREAT_MODEL.md`, TLS reverse proxy configuration, `/v1/admin/*` network isolation, and SQLite backup plan prior to any non-local deployment.

## Known Limitations
- Gateway-side budget enforcement is an admission control, not a provider-enforced hard billing cap.
- Single-instance, single-worker (`--workers 1`) SQLite deployment only; no multi-instance distributed rate limits or shared SQLite files.
- Tool/function calling (`tools`) is explicitly rejected (`400 capability_unsupported`) in `v0.1.0` rather than silently dropped.
- Not formally security-audited or penetration-tested.

## Deviations from Canonical Specification
- None. All frozen decisions and engineering constraints were preserved verbatim.
