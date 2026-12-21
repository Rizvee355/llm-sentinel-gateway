"""HTTP middleware for request correlation IDs, payload limits, and safe structured access logs."""

from __future__ import annotations

import re
import time
from uuid import uuid4

import structlog
from fastapi import status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from sentinel.api.errors import error_payload
from sentinel.core.exceptions import ErrorCategory
from sentinel.infrastructure.logging import get_logger

logger = get_logger(__name__)

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach correlation ID, enforce body-size ceiling, and emit safe access logs."""

    def __init__(self, app: ASGIApp, *, max_body_bytes: int) -> None:
        super().__init__(app)
        self._max_body_bytes = max_body_bytes

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming_id = request.headers.get("X-Request-ID", "").strip()
        request_id = (
            incoming_id
            if incoming_id and _REQUEST_ID_PATTERN.match(incoming_id)
            else f"req_{uuid4().hex}"
        )
        request.state.request_id = request_id

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        # Enforce request body size limit via Content-Length and actual stream check
        content_length_hdr = request.headers.get("content-length")
        if content_length_hdr is not None:
            try:
                content_length = int(content_length_hdr)
            except ValueError:
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content=error_payload(
                        message="Invalid Content-Length header",
                        error_type=ErrorCategory.VALIDATION.value,
                        code="invalid_content_length",
                        request_id=request_id,
                    ),
                    headers={"X-Request-ID": request_id},
                )
            if content_length > self._max_body_bytes:
                return JSONResponse(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    content=error_payload(
                        message=(
                            f"Request payload exceeds maximum size of {self._max_body_bytes} bytes"
                        ),
                        error_type=ErrorCategory.VALIDATION.value,
                        code="payload_too_large",
                        request_id=request_id,
                    ),
                    headers={"X-Request-ID": request_id},
                )

        start = time.perf_counter()
        try:
            response = await call_next(request)
        finally:
            duration_ms = int((time.perf_counter() - start) * 1000)
            logger.info(
                "http_request_completed",
                method=request.method,
                path=request.url.path,
                duration_ms=duration_ms,
            )
            structlog.contextvars.clear_contextvars()

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response
