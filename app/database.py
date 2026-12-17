"""Database engine and session factory.

The schema is owned by Alembic migrations (see `alembic/versions`). The application never
creates or drops tables itself.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import settings


class Base(DeclarativeBase):
    pass


engine = create_async_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_pre_ping=True,
    # Server-side safety limits on every connection. A runaway query or a connection left
    # inside an open transaction can otherwise hold locks forever and stall every request
    # that needs the same wallet.
    connect_args={
        'server_settings': {
            'statement_timeout': str(settings.db_statement_timeout_ms),
            'idle_in_transaction_session_timeout': str(settings.db_idle_in_transaction_timeout_ms),
            'application_name': 'payment-ledger',
        }
    },
)

# expire_on_commit=False: objects stay readable after commit, so we can build responses from
# them without triggering lazy loads (which are not allowed in async SQLAlchemy).
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session per request.

    If the request fails before `commit()`, closing the session rolls the transaction back.
    """
    async with SessionLocal() as session:
        yield session
