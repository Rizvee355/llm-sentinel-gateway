# Implementation Status — LLM Sentinel Gateway

Last updated: 2026-12-24

This document records verified implementation progress, exact commands executed, observed results, defects discovered and fixed, known limitations, and pending external actions.

## Frozen Architectural Decisions Preserved
- Modular monolith in Python 3.12+ (`src/sentinel/`) with FastAPI, Pydantic Settings, SQLAlchemy 2.x, Alembic.
- SQLite-first single-instance persistence (`PRAGMA foreign_keys=ON`, one-time `WAL` header init, `busy_timeout`, `BEGIN IMMEDIATE`). Zero Redis runtime dependency.
- Dual BYOK credential model: `external` (default) + opt-in AES-256-GCM `vault` with AAD binding, key versioning, and external master keys.
- Built-in providers integrated in order (`gemini`, `openrouter`, `bedrock`) and expanded cleanly with native `openai`, native `anthropic`, and configurable `custom` OpenAI-compatible providers.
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
| Stage 11 | `v0.1.0` docs, Docker verification & release prep | Complete | Complete doc suite & examples written; Docker build + non-root `uid=10001` + hardened Compose verified |
| **Stage 12 (Expansion)** | **Native OpenAI, Native Anthropic, Custom OpenAI-Compatible Providers & SSRF/DNS-Rebinding Controls** | **Complete** | Alembic `0006_custom_providers`, `OpenAIAdapter`, `AnthropicAdapter`, `CustomOpenAICompatibleAdapter`, `CustomProviderService`, `ssrf.py`; Ruff 0 errors, Pyright 0 errors, **58 passed / 5 deselected (live)**, **82% coverage**, `pip-audit` **0 CVEs** |
| **Stage 13 (Terminal Verification)** | **Full 13-Area Verification Matrix + Live-Process Uvicorn E2E Suite** | **Complete** | Executed `scripts/verify_e2e_terminal.py` (all checks PASS including 16-way live HTTP concurrency burst `3` admitted / `13` denied at `600/1000` micro-USD and all 6 provider transports), Docker restart persistence for users & custom providers, and all 13 areas documented in `docs/VERIFICATION_MATRIX.md` |
| **Stage 14 (User Docs & Integration)** | **Developer Guides (`docs/guides/`), AI Agent Prompts & Verified Examples** | **Complete** | Audited code/schemas/catalogs against docs (removed nonexistent `gpt-4.1-nano` & `/redoc` claims, documented `.env` vs `os.environ` & `data/` migration prerequisite); reorganized into 8 `docs/guides/` files; live-verified `examples/python_openai_sdk.py` (official `openai` SDK), `examples/node_openai_sdk.mjs` (official `openai` SDK), `examples/curl_examples.sh`, and `php -l examples/laravel_http_client.php` |
| **Stage 15 (`v0.2.0` Final Release & Distribution)** | **`tool_calls`, Native `/v1/messages` Ingress, Standalone Wheel, GHCR/PyPI CI, MkDocs Material Site, `llms.txt`, Canonical Apache-2.0, `media/demo-video` Branch** | **Complete** | Added `tool_calls`/`tool_use` normalization + `POST /v1/messages` ingress + standalone wheel (`sentinel-gateway migrate`), fixed canonical `Apache-2.0` `LICENSE`, moved `video-project/` to `media/demo-video`, built `mkdocs build --strict` (0 warnings, `sitemap.xml`, `robots.txt`, OpenGraph, `SoftwareSourceCode` JSON-LD), verified **62 passed / 5 deselected (`81%` cov)**, `pip-audit` `0` CVEs, standalone wheel install + boot outside repo, hardened non-root read-only Docker (`uid=10001`), and `scripts/verify_e2e_terminal.py` PASS |

## Defects Identified and Resolved During Build & Terminal Verification
1. **Alembic deprecation warning:** Added `path_separator = os` in `alembic.ini`.
2. **Vulnerability audit findings (`pip-audit`):** Upgraded `cryptography>=50.0.0,<51.0.0`, `pytest>=9.0.3,<10.0.0`, and `pytest-asyncio>=1.0.0,<2.0.0`; verified `0` known vulnerabilities.
3. **Over-broad log redaction on `credential_mode`:** Added `"credential_mode"` to the explicit non-secret allowlist in `src/sentinel/infrastructure/logging/redaction.py`.
4. **SQLite WAL header contention under concurrent HTTP bursts (`NullPool`):** Discovered via live-process 16-way HTTP burst in `scripts/verify_e2e_terminal.py`. Fixed by running `PRAGMA journal_mode = WAL` once at engine initialization via `engine.raw_connection()` outside any transaction (`src/sentinel/infrastructure/database/engine.py`).
5. **SQLite deferred `BEGIN` read-to-write lock upgrades & nested write-lock self-deadlock:** Switched standalone write transactions in `UsageAndPricingService.record_usage()` and `AuditService.record()` to `BEGIN IMMEDIATE`, and refactored `AuthService.authenticate_client_key()` into a pure read-only lookup followed by separate `BEGIN IMMEDIATE` audit commits and debounced `last_used_at` updates.
6. **Secondary write failures masking `budget_unverifiable` during DB outages:** Guarded best-effort `last_used_at` updates (`auth/service.py`) and `_record_denied_usage()` (`orchestrator.py`) against `DatabaseUnavailableError` so database write outages consistently fail closed with `503 budget_unverifiable`.

## Unverified External Integrations (Maintainer Opt-In Required)
Live paid cloud provider calls were intentionally NOT executed during autonomous build/verification:
- **Google Gemini live smoke test:** `SENTINEL_RUN_LIVE_TESTS=1 GEMINI_API_KEY=... uv run pytest -m live -k gemini -v`
- **OpenRouter live smoke test:** `SENTINEL_RUN_LIVE_TESTS=1 OPENROUTER_API_KEY=... uv run pytest -m live -k openrouter -v`
- **AWS Bedrock live smoke test:** `SENTINEL_RUN_LIVE_TESTS=1 SENTINEL_LIVE_BEDROCK=1 AWS_REGION=... uv run pytest -m live -k bedrock -v`
- **OpenAI live smoke test:** `SENTINEL_RUN_LIVE_TESTS=1 OPENAI_API_KEY=... uv run pytest -m live -k openai -v`
- **Anthropic live smoke test:** `SENTINEL_RUN_LIVE_TESTS=1 ANTHROPIC_API_KEY=... uv run pytest -m live -k anthropic -v`

## Pending Human-in-the-Loop Release Actions
- Run opt-in live smoke tests with personal credentials for desired cloud providers.
- Review `docs/security/CREDENTIAL_VAULT_GUIDE.md` before enabling vault mode.
- Review complete git history/diff before publishing to GitHub or creating any release tag (`v0.1.0` / `v0.2.0`).
- Place behind a TLS reverse proxy and network-isolate `/v1/admin/*` before any non-local deployment.

## Known Limitations
- Gateway-side budget enforcement is an admission control, not a provider-enforced hard billing cap.
- Single-instance, single-worker (`--workers 1`) SQLite deployment only; no multi-instance distributed rate limits or shared SQLite files.
- OpenAI-compatible third-party endpoints vary in streaming usage reporting and structured output behavior; configure capability flags per custom provider.
- Tool/function calling (`tools`) is explicitly rejected (`400 capability_unsupported`) rather than silently dropped.
- Not formally security-audited or penetration-tested.

## Deviations from Canonical Specification
- None. All frozen architectural decisions and engineering constraints were preserved verbatim, and the provider expansion was explicitly authorized via the continuation directive and documented in `ADR-005`.
