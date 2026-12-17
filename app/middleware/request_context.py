"""Per-request context: a request id, one access log line, a latency metric, and a safe 500."""

from __future__ import annotations

import re
import time
import uuid

import structlog
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.errors import error_body
from app.services.metrics import HTTP_REQUEST_DURATION

logger = structlog.get_logger('http')

# Reuse a caller's request id (e.g. from a load balancer) only if it looks sane.
_SAFE_REQUEST_ID = re.compile(r'[A-Za-z0-9._-]{1,64}')


class RequestContextMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get('X-Request-ID', '')
        request_id = incoming if _SAFE_REQUEST_ID.fullmatch(incoming) else str(uuid.uuid4())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # Never leak a stack trace to the client. Log it with the request id instead.
            logger.exception('unhandled_error', method=request.method, path=request.url.path)
            response = JSONResponse(error_body(request, 'INTERNAL_ERROR', 'Something went wrong on our side'), 500)
        duration = time.perf_counter() - start

        # Label by route template (/accounts/{account_id}), not the raw path, to keep metric cardinality bounded.
        route = request.scope.get('route')
        route_label = getattr(route, 'path', 'unmatched')
        HTTP_REQUEST_DURATION.labels(request.method, route_label, str(response.status_code)).observe(duration)

        response.headers['X-Request-ID'] = request_id
        logger.info(
            'request',
            method=request.method,
            route=route_label,
            status=response.status_code,
            duration_ms=round(duration * 1000, 2),
        )
        return response
