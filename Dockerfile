# Multi-stage Dockerfile for LLM Sentinel Gateway (single-instance SQLite MVP)
FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:0.6.14 /uv /uvx /bin/

WORKDIR /app

# Install dependencies from locked manifest first for layer caching
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Copy source and install project package
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./
RUN uv sync --frozen --no-dev

FROM python:3.12-slim-bookworm AS runtime

LABEL org.opencontainers.image.title="LLM Sentinel Gateway" \
      org.opencontainers.image.description="Self-hosted, BYOK multi-provider LLM gateway with OpenAI & Anthropic Messages APIs, atomic micro-USD SQLite budgets, deterministic fallback, and defense-in-depth security." \
      org.opencontainers.image.source="https://github.com/Rizvee355/llm-sentinel-gateway" \
      org.opencontainers.image.url="https://rizvee355.github.io/llm-sentinel-gateway/" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    SENTINEL_HOST=0.0.0.0 \
    SENTINEL_PORT=8000 \
    SENTINEL_DATABASE_URL=sqlite:////data/sentinel.db

RUN groupadd --system --gid 10001 sentinel \
    && useradd --system --uid 10001 --gid sentinel --home-dir /app --shell /usr/sbin/nologin sentinel \
    && mkdir -p /data \
    && chown -R sentinel:sentinel /data

WORKDIR /app

COPY --from=builder --chown=sentinel:sentinel /app/.venv /app/.venv
COPY --from=builder --chown=sentinel:sentinel /app/src /app/src
COPY --from=builder --chown=sentinel:sentinel /app/migrations /app/migrations
COPY --from=builder --chown=sentinel:sentinel /app/alembic.ini /app/alembic.ini
COPY --chown=sentinel:sentinel scripts/docker-entrypoint.sh /app/scripts/docker-entrypoint.sh
RUN chmod +x /app/scripts/docker-entrypoint.sh

USER sentinel

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
