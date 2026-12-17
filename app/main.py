"""The API process:  uvicorn app.main:app"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import Response

from app.config import settings
from app.database import engine
from app.errors import register_error_handlers
from app.logging_setup import configure_logging
from app.middleware.request_context import RequestContextMiddleware
from app.routers import accounts, admin, auth, deposits, payouts, transfers, withdrawals
from app.services.rate_limiter import limiter

configure_logging()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await limiter.close()
    await engine.dispose()


app = FastAPI(
    title='Payment Ledger',
    version='2.0.0',
    description='Double-entry wallet ledger with idempotent, concurrency-safe money movement.',
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=['GET', 'POST'],
    allow_headers=['Authorization', 'Content-Type', 'Idempotency-Key', 'X-Request-ID'],
    expose_headers=['Idempotent-Replayed', 'X-Request-ID', 'Retry-After'],
)
app.add_middleware(RequestContextMiddleware)
register_error_handlers(app)

for module in (auth, accounts, deposits, withdrawals, payouts, transfers, admin):
    app.include_router(module.router, prefix='/api/v1')


@app.get('/health', tags=['ops'])
async def health() -> dict[str, str]:
    """Liveness: the process is up. Deliberately checks nothing else."""
    return {'status': 'ok'}


@app.get('/ready', tags=['ops'])
async def ready() -> JSONResponse:
    """Readiness: can this process serve traffic? (Load balancers route only to ready instances.)"""
    checks: dict[str, str] = {}
    try:
        async with engine.connect() as conn:
            await conn.execute(text('SELECT 1'))
        checks['database'] = 'ok'
    except Exception:
        checks['database'] = 'unavailable'
    # The rate limiter fails open, so a Redis outage is reported but does not make us unready.
    checks['redis'] = 'ok' if await limiter.ping() else 'degraded'
    healthy = checks['database'] == 'ok'
    return JSONResponse({'status': 'ok' if healthy else 'unavailable', **checks}, 200 if healthy else 503)


@app.get('/metrics', tags=['ops'], include_in_schema=False)
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
