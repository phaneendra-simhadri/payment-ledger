"""Bounded waiting: a stuck transaction must not make every request for a wallet hang."""

from __future__ import annotations

import asyncio
from decimal import Decimal

from sqlalchemy import text

from app.config import settings
from app.database import SessionLocal
from tests.helpers import balance, count, funded_user, register, transfer


async def test_lock_timeout_answers_503_and_the_retry_succeeds(client, monkeypatch):
    monkeypatch.setattr(settings, 'db_lock_timeout_ms', 200)
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')

    async with SessionLocal() as stuck:
        # Some other transaction holds Alice's wallet and does not let go.
        await stuck.execute(text('SELECT 1 FROM accounts WHERE id = :id FOR UPDATE'), {'id': alice.wallet_id})
        started = asyncio.get_running_loop().time()
        busy = await transfer(client, alice, bob.wallet_id, '10.00', key='pay-bob')
        waited = asyncio.get_running_loop().time() - started
        await stuck.rollback()

    assert busy.status_code == 503
    assert busy.json()['error'] == 'TRY_AGAIN'
    assert busy.headers['Retry-After'] == '1'
    assert waited < 2  # gave up after the lock timeout instead of hanging
    assert await count('transactions') == 1  # only the deposit: the timed-out request stored nothing

    retry = await transfer(client, alice, bob.wallet_id, '10.00', key='pay-bob')
    assert retry.status_code == 201
    assert retry.headers['Idempotent-Replayed'] == 'false'  # first time it actually ran
    assert await balance(client, alice) == Decimal('90.00')


async def test_connections_carry_server_side_safety_limits():
    async with SessionLocal() as session:
        statement = await session.scalar(text('SHOW statement_timeout'))
        idle = await session.scalar(text('SHOW idle_in_transaction_session_timeout'))
        name = await session.scalar(text('SHOW application_name'))
    assert (statement, idle, name) == ('15s', '30s', 'payment-ledger')
    assert settings.db_lock_timeout_ms > 0  # applied per transaction with SET LOCAL, see ledger.set_lock_timeout


async def test_other_database_errors_are_not_disguised_as_busy(client, monkeypatch):
    """Only 'gave up waiting' errors become 503. A real bug must still surface as a 500."""
    from app.services import ledger

    async def broken(*args, **kwargs):
        async with SessionLocal() as session:
            await session.execute(text('SELECT * FROM table_that_does_not_exist'))

    monkeypatch.setattr(ledger, 'system_account_id', broken)
    alice = await register(client, 'Alice')
    response = await client.post(
        '/api/v1/deposits', headers={**alice.headers, 'Idempotency-Key': 'k1'},
        json={'account_id': alice.wallet_id, 'amount': '1.00', 'currency': 'INR'},
    )
    assert response.status_code == 500
    assert response.json()['error'] == 'INTERNAL_ERROR'
    assert 'table_that_does_not_exist' not in response.text  # no internals leak to the client
