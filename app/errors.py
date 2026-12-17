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
from starlette.exceptions import HTTPException as StarletteHTTPException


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

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: 'NOT_FOUND', 405: 'METHOD_NOT_ALLOWED'}.get(exc.status_code, 'HTTP_ERROR')
        return JSONResponse(error_body(request, code, str(exc.detail)), exc.status_code, headers=getattr(exc, 'headers', None))
