"""Application factory and composition root for LLM Sentinel Gateway."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from sentinel import __version__
from sentinel.api.errors import register_exception_handlers
from sentinel.api.middleware import RequestContextMiddleware
from sentinel.api.routes.admin import router as admin_router
from sentinel.api.routes.anthropic_messages import router as anthropic_messages_router
from sentinel.api.routes.health import router as health_router
from sentinel.api.routes.inference import router as inference_router
from sentinel.config import Settings
from sentinel.core.interfaces.providers import ProviderAdapter
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.logging import configure_logging, get_logger
from sentinel.infrastructure.observability import GatewayMetrics, configure_tracing
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthService
from sentinel.modules.budgets import BudgetService
from sentinel.modules.credentials import build_credential_resolver
from sentinel.modules.providers import (
    AnthropicAdapter,
    BedrockAdapter,
    CustomProviderService,
    GeminiAdapter,
    OpenAIAdapter,
    OpenRouterAdapter,
    ProviderRegistry,
)
from sentinel.modules.rate_limits import RateLimitService
from sentinel.modules.routing import GatewayOrchestrator, RoutingService
from sentinel.modules.usage import UsageAndPricingService

logger = get_logger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    provider_adapters: list[ProviderAdapter] | None = None,
) -> FastAPI:
    """Construct and wire the FastAPI application without side effects at import time."""
    resolved_settings = settings if settings is not None else Settings()
    configure_logging(resolved_settings)
    configure_tracing(resolved_settings)

    db_manager = DatabaseManager(resolved_settings)
    audit_service = AuditService(db_manager)
    auth_service = AuthService(db_manager, resolved_settings, audit_service)
    credential_resolver = build_credential_resolver(resolved_settings, db_manager, audit_service)
    usage_service = UsageAndPricingService(db_manager, audit_service)
    budget_service = BudgetService(db_manager, audit_service)
    rate_limit_service = RateLimitService(
        default_rpm=resolved_settings.default_rate_limit_rpm,
        default_max_concurrency=resolved_settings.default_max_concurrency,
    )
    metrics = GatewayMetrics()

    adapters: list[ProviderAdapter] = (
        list(provider_adapters)
        if provider_adapters is not None
        else [
            GeminiAdapter(),
            OpenRouterAdapter(
                site_url=resolved_settings.openrouter_site_url,
                app_name=resolved_settings.openrouter_app_name,
            ),
            BedrockAdapter(default_region=resolved_settings.bedrock_region),
            OpenAIAdapter(
                organization=resolved_settings.openai_organization,
                project=resolved_settings.openai_project,
            ),
            AnthropicAdapter(
                api_version=resolved_settings.anthropic_api_version,
            ),
        ]
    )
    provider_registry = ProviderRegistry(adapters)
    custom_provider_service = CustomProviderService(
        db_manager,
        resolved_settings,
        provider_registry,
        audit_service,
    )
    if provider_adapters is None:
        custom_provider_service.load_into_registry()

    routing_service = RoutingService(db_manager, provider_registry, audit_service)
    orchestrator = GatewayOrchestrator(
        settings=resolved_settings,
        registry=provider_registry,
        routing_service=routing_service,
        credential_resolver=credential_resolver,
        usage_service=usage_service,
        budget_service=budget_service,
        rate_limit_service=rate_limit_service,
        audit_service=audit_service,
        metrics=metrics,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        readiness = db_manager.inspect_readiness()
        logger.info(
            "gateway_starting",
            version=__version__,
            env=resolved_settings.env,
            credential_mode=resolved_settings.credential_mode,
            providers=provider_registry.list_providers(),
            database_path=db_manager.safe_database_path,
            database_ready=readiness.ready,
            database_status=readiness.status,
            alembic_revisions=list(readiness.current_revisions),
            expected_alembic_revisions=list(readiness.expected_revisions),
            missing_tables_count=len(readiness.missing_tables),
            admin_auth_configured=resolved_settings.admin_api_key is not None,
        )
        if not readiness.ready:
            logger.warning(
                "gateway_database_not_ready",
                database_path=db_manager.safe_database_path,
                database_status=readiness.status,
                missing_tables=list(readiness.missing_tables),
                alembic_revisions=list(readiness.current_revisions),
                expected_alembic_revisions=list(readiness.expected_revisions),
            )
        yield
        logger.info("gateway_stopping")
        db_manager.dispose()

    app = FastAPI(
        title="LLM Sentinel Gateway",
        version=__version__,
        description=(
            "Self-hosted, BYOK multi-provider LLM gateway focused on deterministic routing, "
            "transparent usage accounting, and enforceable gateway-side budget admission controls."
        ),
        lifespan=lifespan,
        docs_url="/docs" if resolved_settings.env != "production" else None,
        redoc_url=None,
    )

    app.state.settings = resolved_settings
    app.state.db = db_manager
    app.state.audit_service = audit_service
    app.state.auth_service = auth_service
    app.state.credential_resolver = credential_resolver
    app.state.usage_service = usage_service
    app.state.budget_service = budget_service
    app.state.rate_limit_service = rate_limit_service
    app.state.provider_registry = provider_registry
    app.state.custom_provider_service = custom_provider_service
    app.state.routing_service = routing_service
    app.state.orchestrator = orchestrator
    app.state.metrics = metrics

    app.add_middleware(
        RequestContextMiddleware,
        max_body_bytes=resolved_settings.max_request_body_bytes,
    )

    if resolved_settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_settings.cors_allowed_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "X-Request-ID",
                "X-Admin-Key",
                "x-api-key",
                "anthropic-version",
            ],
        )

    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(admin_router)
    app.include_router(inference_router)
    app.include_router(anthropic_messages_router)

    return app


def run_migrations(database_url: str | None = None) -> None:
    """Apply Alembic migrations from bundled wheel assets or repository checkout."""
    from pathlib import Path

    from alembic import command
    from alembic.config import Config

    pkg_dir = Path(__file__).resolve().parent
    bundled_migrations = pkg_dir / "_migrations"
    repo_migrations = pkg_dir.parent.parent / "migrations"
    migrations_dir = bundled_migrations if bundled_migrations.is_dir() else repo_migrations
    if not migrations_dir.is_dir():
        raise FileNotFoundError(
            f"Could not locate Alembic migrations directory (checked {bundled_migrations} "
            f"and {repo_migrations})"
        )

    url = database_url or Settings().database_url
    if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
        db_file = Path(url.removeprefix("sqlite:///"))
        if str(db_file):
            db_file.parent.mkdir(parents=True, exist_ok=True)

    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")


def cli() -> None:
    """Run the gateway (``sentinel-gateway [serve]``) or apply migrations (``migrate``)."""
    import sys

    args = sys.argv[1:]
    if args and args[0] == "migrate":
        run_migrations()
        return
    if args and args[0] in ("-h", "--help"):
        print(
            "Usage: sentinel-gateway [serve | migrate | --version]\n"
            "  serve      Start the single-worker Uvicorn server (default)\n"
            "  migrate    Apply Alembic SQLite migrations to SENTINEL_DATABASE_URL\n"
            "  --version  Print gateway version and exit"
        )
        return
    if args and args[0] in ("-V", "--version"):
        print(f"llm-sentinel-gateway {__version__}")
        return

    settings = Settings()
    uvicorn.run(
        "sentinel.main:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        workers=1,
        log_config=None,
    )
