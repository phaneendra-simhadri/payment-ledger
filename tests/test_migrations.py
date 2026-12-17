"""Migrations must work on a database that already holds money, not only on an empty one."""

from __future__ import annotations

import asyncio
import os
from decimal import Decimal

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.database import SessionLocal, engine
from app.jobs.reconciliation import run_reconciliation
from tests.helpers import API, deposit, register


def alembic_config() -> Config:
    config = Config('alembic.ini')
    config.attributes['database_url'] = os.environ['DATABASE_URL']
    return config


async def migrate(target: str, direction: str) -> None:
    # Pooled connections cache prepared statements for the old schema; start fresh around a change.
    await engine.dispose()
    await asyncio.to_thread(getattr(command, direction), alembic_config(), target)
    await engine.dispose()


async def test_0002_numbers_existing_entries_in_time_order_and_backfills_running_balances(client):
    alice = await register(client, 'Alice')
    await migrate('0001_initial_schema', 'downgrade')
    try:
        # History written by the old version. Inserted out of time order on purpose: the
        # migration must number entries by when they happened, not by when rows were written.
        async with engine.begin() as conn:
            user_id = await conn.scalar(text('SELECT owner_id FROM accounts WHERE id = :id'), {'id': alice.wallet_id})
            bank_id = await conn.scalar(text("SELECT id FROM accounts WHERE account_type = 'system_bank' AND currency = 'INR'"))
            for key, kind, amount, minute, wallet_side in (
                ('k1', 'deposit', '100.00', 1, 'credit'),
                ('k3', 'withdrawal', '30.00', 3, 'debit'),
                ('k2', 'deposit', '5.00', 2, 'credit'),
            ):
                txn_id = await conn.scalar(
                    text("""INSERT INTO transactions
                                   (initiated_by, idempotency_key, request_hash, type, amount, currency, created_at)
                            VALUES (:user, :key, 'legacy', :kind, :amount, 'INR',
                                    TIMESTAMPTZ '2026-01-01 10:00Z' + make_interval(mins => :minute))
                            RETURNING id"""),
                    {'user': user_id, 'key': key, 'kind': kind, 'amount': amount, 'minute': minute},
                )
                bank_side = 'debit' if wallet_side == 'credit' else 'credit'
                for account, direction in ((alice.wallet_id, wallet_side), (bank_id, bank_side)):
                    await conn.execute(
                        text("""INSERT INTO ledger_entries (transaction_id, account_id, direction, amount, created_at)
                                VALUES (:txn, :account, :direction, :amount,
                                        TIMESTAMPTZ '2026-01-01 10:00Z' + make_interval(mins => :minute))"""),
                        {'txn': txn_id, 'account': account, 'direction': direction, 'amount': amount, 'minute': minute},
                    )
            await conn.execute(text("UPDATE accounts SET balance = 75.00 WHERE id = :id"), {'id': alice.wallet_id})
    finally:
        await migrate('head', 'upgrade')

    # Old money still behaves: the next deposit continues the running balance.
    assert (await deposit(client, alice, '10.00')).status_code == 201
    history = (await client.get(f'{API}/accounts/{alice.wallet_id}/transactions', headers=alice.headers)).json()
    assert [(item['amount'], item['balance_after']) for item in history['items']] == [
        ('10.00', '85.00'), ('30.00', '75.00'), ('5.00', '105.00'), ('100.00', '100.00'),
    ]
    async with SessionLocal() as session:
        bank_running = await session.scalar(text("""
            SELECT COUNT(*) FROM ledger_entries e JOIN accounts a ON a.id = e.account_id
             WHERE a.account_type = 'system_bank' AND e.balance_after IS NOT NULL"""))
    assert bank_running == 0  # system accounts are never locked, so they get no running balance
    async with SessionLocal() as session:
        report = await run_reconciliation(session)
    assert report.status == 'ok', report.details
    assert Decimal(report.details['global_net']) == 0


async def test_append_only_trigger_is_back_on_after_the_backfill(client):
    alice = await register(client, 'Alice')
    await deposit(client, alice, '1.00')
    async with SessionLocal() as session:
        try:
            await session.execute(text('UPDATE ledger_entries SET balance_after = 999'))
        except Exception as exc:  # noqa: BLE001
            assert 'append-only' in str(exc)
        else:
            raise AssertionError('ledger_entries accepted an UPDATE')
