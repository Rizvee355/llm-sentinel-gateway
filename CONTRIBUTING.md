# Contributing to LLM Sentinel Gateway

Thank you for your interest in contributing to LLM Sentinel Gateway.

## Development Setup

```bash
uv sync --frozen --dev
uv run alembic upgrade head
```

## Mandatory Quality Gates

All pull requests must pass the same checks enforced by `.github/workflows/ci.yml`:

```bash
uv run ruff check src tests migrations
uv run ruff format --check src tests migrations
uv run pyright
uv run pytest -m "not live" --cov=sentinel --cov-report=term-missing
uv run pip-audit --desc --skip-editable
```

## Engineering Standards

1. **Preserve Module Boundaries:** Never import FastAPI, SQLAlchemy, httpx, or boto3 inside `src/sentinel/core/`.
2. **Integer Money Only:** All monetary calculations must use integer `micro-USD` (`compute_cost_micro_usd`). Floating-point money is prohibited.
3. **Zero Secrets in Tests or Docs:** Never commit real API keys, tokens, master keys, or live provider dumps containing sensitive values. Live provider tests must be marked `@pytest.mark.live` and skipped unless `SENTINEL_RUN_LIVE_TESTS=1`.
4. **ADRs for Architectural Changes:** Any change affecting persistence backends, credential storage, routing semantics, or frozen architecture decisions requires a new ADR under `docs/adr/` before implementation.
5. **Meaningful Adversarial Tests:** Never weaken or delete tests to get green CI. New security or accounting features must include tests verifying failure and fail-closed paths.
6. **Small, Focused Commits:** Keep diffs reviewable and update `CHANGELOG.md` and relevant documentation whenever user-visible behavior changes.
