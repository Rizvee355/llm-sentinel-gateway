"""Safe liveness and readiness probes with zero secret or DSN exposure."""

from __future__ import annotations

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from sentinel import __version__
from sentinel.infrastructure.database import DatabaseManager

router = APIRouter(tags=["operations"])


class HealthResponse(BaseModel):
    status: str
    version: str


class ReadinessChecks(BaseModel):
    database: str


class ReadinessResponse(BaseModel):
    status: str
    version: str
    checks: ReadinessChecks


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Process liveness check. Never exposes configuration, paths, or secrets."""
    return HealthResponse(status="ok", version=__version__)


@router.get("/ready", response_model=ReadinessResponse)
async def ready(request: Request) -> JSONResponse:
    """Dependency readiness check verifying database reachability safely."""
    db: DatabaseManager = request.app.state.db
    db_ok = db.check_readiness()
    payload = ReadinessResponse(
        status="ready" if db_ok else "not_ready",
        version=__version__,
        checks=ReadinessChecks(database="ok" if db_ok else "unavailable"),
    )
    http_status = status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=http_status, content=payload.model_dump())
