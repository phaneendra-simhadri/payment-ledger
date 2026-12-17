"""One error shape for the whole API.

Every error response looks like:
    {"error": "INSUFFICIENT_FUNDS", "message": "...", "request_id": "..."}
so clients can branch on `error` and support can trace `request_id` in the logs.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.services.metrics import DATABASE_BUSY

# PostgreSQL errors that mean "the database gave up waiting", not "the request is wrong". The
# transaction was rolled back and nothing was stored, so retrying with the same
# Idempotency-Key is safe. They are answered 503 with Retry-After instead of a generic 500.
RETRYABLE_SQLSTATES = {
    '55P03': 'lock_timeout',          # lock_not_available: waited longer than lock_timeout
    '57014': 'statement_timeout',     # query_canceled: ran longer than statement_timeout
    '40P01': 'deadlock',              # deadlock_detected (lock ordering should make this impossible)
    '40001': 'serialization_failure',
}


def sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, 'sqlstate', None) or getattr(exc.orig, 'pgcode', None)


class ApiError(Exception):
    def __init__(
        self, status_code: int, code: str, message: str, details: Any = None, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def error_body(request: Request, code: str, message: str, details: Any = None) -> dict[str, Any]:
    body: dict[str, Any] = {'error': code, 'message': message}
    if details is not None:
        body['details'] = details
    request_id = structlog.contextvars.get_contextvars().get('request_id')
    if request_id:
        body['request_id'] = request_id
    return body


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(error_body(request, exc.code, exc.message, exc.details), exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        problems = [
            {'field': '.'.join(str(part) for part in error['loc'] if part != 'body'), 'message': error['msg']}
            for error in exc.errors()
        ]
        first = problems[0]
        message = f"{first['field']}: {first['message']}" if first['field'] else first['message']
        return JSONResponse(error_body(request, 'VALIDATION_ERROR', message, problems), 422)

    @app.exception_handler(DBAPIError)
    async def handle_database_error(request: Request, exc: DBAPIError) -> JSONResponse:
        reason = RETRYABLE_SQLSTATES.get(sqlstate(exc) or '')
        if reason is None:
            raise exc  # a real bug: let the request middleware log it and answer a generic 500
        DATABASE_BUSY.labels(reason).inc()
        structlog.get_logger(__name__).warning('database_busy', reason=reason)
        return JSONResponse(
            error_body(request, 'TRY_AGAIN', 'The service is busy. Retry the request with the same Idempotency-Key.'),
            503,
            headers={'Retry-After': '1'},
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: 'NOT_FOUND', 405: 'METHOD_NOT_ALLOWED'}.get(exc.status_code, 'HTTP_ERROR')
        return JSONResponse(error_body(request, code, str(exc.detail)), exc.status_code, headers=getattr(exc, 'headers', None))
