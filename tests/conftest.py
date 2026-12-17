"""Test setup. Tests run against a real PostgreSQL database, never SQLite.

Row locks, CHECK constraints, triggers and SKIP LOCKED are exactly what we are testing, and
SQLite has none of them. Point TEST_DATABASE_URL at an empty database you are happy to wipe.
"""

from __future__ import annotations

import asyncio
import os

# Settings are read when `app` is imported, so the environment must be set before that.
os.environ['ENVIRONMENT'] = 'test'
os.environ['DATABASE_URL'] = os.environ.get(
    'TEST_DATABASE_URL', 'postgresql+asyncpg://postgres:postgres@localhost:5432/payment_ledger_test'
)
os.environ['REDIS_URL'] = ''
os.environ['RATE_LIMIT_ENABLED'] = 'false'
os.environ['WEBHOOK_URL'] = 'http://receiver.test/webhooks'
os.environ['WEBHOOK_SECRET'] = 'test-webhook-secret'
os.environ['ADMIN_API_KEY'] = 'test-admin-key'
os.environ['DB_POOL_SIZE'] = '20'
os.environ['DB_MAX_OVERFLOW'] = '30'
# Several tests deliberately queue ~100 requests on one wallet to prove correctness under
# contention. On a slow CI runner the last of them can wait longer than the 3 s production
# lock timeout and get 503, which those tests are not about. The test that proves the 503 path
# sets its own 200 ms timeout.
os.environ['DB_LOCK_TIMEOUT_MS'] = '30000'

from collections.abc import AsyncIterator  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.services.rate_limiter import limiter  # noqa: E402


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Run every async test on one event loop, the one the shared connection pool lives on.
    session_loop = pytest.mark.asyncio(loop_scope='session')
    for item in items:
        if pytest_asyncio.is_async_test(item):
            item.add_marker(session_loop, append=False)


@pytest.fixture(scope='session', autouse=True)
def migrated_database() -> None:
    """Build the schema with the real migrations (which also tests that they work)."""
    asyncio.run(_wipe_leftovers())
    config = Config('alembic.ini')
    config.attributes['database_url'] = os.environ['DATABASE_URL']
    command.downgrade(config, 'base')
    command.upgrade(config, 'head')


async def _wipe_leftovers() -> None:
    """Empty every table left by an earlier run that crashed before its cleanup.

    Downgrading cannot delete system accounts that ledger entries still point to.
    """
    temporary = create_async_engine(os.environ['DATABASE_URL'], poolclass=NullPool)
    async with temporary.begin() as conn:
        tables = list(await conn.scalars(text(
            "SELECT quote_ident(tablename) FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
        )))
        if tables:
            await conn.execute(text(f"TRUNCATE {', '.join(tables)} CASCADE"))
    await temporary.dispose()


@pytest_asyncio.fixture(autouse=True)
async def clean_database(migrated_database: None) -> AsyncIterator[None]:
    yield
    # TRUNCATE does not fire the append-only row triggers, so tests can reset the ledger.
    async with engine.begin() as conn:
        await conn.execute(text('TRUNCATE ledger_entries, webhook_deliveries, payouts, transactions, reconciliation_logs'))
        await conn.execute(text('DELETE FROM accounts WHERE owner_id IS NOT NULL'))
        await conn.execute(text('DELETE FROM users'))
    limiter._memory.clear()


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as http:
        yield http


@pytest_asyncio.fixture
async def session():
    async with SessionLocal() as db:
        yield db
