"""The database enforces the ledger's rules on its own, even against code that bypasses the API.

These tests write SQL directly, the way a buggy service or a careless manual fix would.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.database import SessionLocal
from tests.helpers import funded_user, register, transfer


async def _first_transaction_id() -> str:
    async with SessionLocal() as session:
        return str(await session.scalar(text('SELECT id FROM transactions LIMIT 1')))


async def test_ledger_entries_cannot_be_updated(client):
    await funded_user(client, 'Alice', '100.00')
    async with SessionLocal() as session:
        with pytest.raises(DBAPIError, match='append-only'):
            await session.execute(text('UPDATE ledger_entries SET amount = 1000000'))


async def test_ledger_entries_cannot_be_deleted(client):
    await funded_user(client, 'Alice', '100.00')
    async with SessionLocal() as session:
        with pytest.raises(DBAPIError, match='append-only'):
            await session.execute(text('DELETE FROM ledger_entries'))


async def test_transactions_cannot_be_rewritten(client):
    await funded_user(client, 'Alice', '100.00')
    async with SessionLocal() as session:
        with pytest.raises(DBAPIError, match='append-only'):
            await session.execute(text("UPDATE transactions SET description = 'edited'"))


async def test_an_unbalanced_transaction_cannot_commit(client):
    alice = await register(client, 'Alice')
    async with SessionLocal() as session:
        txn_id = await session.scalar(text("""
            INSERT INTO transactions (initiated_by, idempotency_key, request_hash, type, amount, currency)
            SELECT owner_id, 'manual', 'x', 'deposit', 500, 'INR' FROM accounts WHERE id = :wallet
            RETURNING id
        """), {'wallet': alice.wallet_id})
        # Credit the wallet, with no matching debit anywhere: money out of thin air.
        await session.execute(
            text("INSERT INTO ledger_entries (transaction_id, account_id, direction, amount) VALUES (:t, :a, 'credit', 500)"),
            {'t': txn_id, 'a': alice.wallet_id},
        )
        with pytest.raises(IntegrityError, match='unbalanced'):
            await session.commit()


async def test_a_transaction_without_entries_cannot_commit(client):
    alice = await register(client, 'Alice')
    async with SessionLocal() as session:
        await session.execute(text("""
            INSERT INTO transactions (initiated_by, idempotency_key, request_hash, type, amount, currency)
            SELECT owner_id, 'empty', 'x', 'deposit', 5, 'INR' FROM accounts WHERE id = :wallet
        """), {'wallet': alice.wallet_id})
        with pytest.raises(IntegrityError, match='unbalanced'):
            await session.commit()


async def test_an_extra_entry_cannot_unbalance_an_existing_transaction(client):
    alice = await funded_user(client, 'Alice', '100.00')
    txn_id = await _first_transaction_id()
    async with SessionLocal() as session:
        await session.execute(
            text("INSERT INTO ledger_entries (transaction_id, account_id, direction, amount) VALUES (:t, :a, 'credit', 1)"),
            {'t': txn_id, 'a': alice.wallet_id},
        )
        with pytest.raises(IntegrityError, match='unbalanced'):
            await session.commit()


async def test_a_wallet_balance_cannot_go_negative(client):
    alice = await funded_user(client, 'Alice', '100.00')
    async with SessionLocal() as session:
        with pytest.raises(IntegrityError, match='ck_accounts_wallet_not_negative'):
            await session.execute(text('UPDATE accounts SET balance = -1 WHERE id = :id'), {'id': alice.wallet_id})


async def test_a_user_has_at_most_one_wallet_per_currency(client):
    alice = await register(client, 'Alice')
    async with SessionLocal() as session:
        with pytest.raises(IntegrityError, match='uq_accounts_owner_currency'):
            await session.execute(text("""
                INSERT INTO accounts (owner_id, account_type, currency)
                SELECT owner_id, 'user_wallet', 'INR' FROM accounts WHERE id = :id
            """), {'id': alice.wallet_id})


async def test_api_transfers_satisfy_every_constraint(client):
    """Sanity check: normal API traffic commits cleanly under all of the triggers."""
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    assert (await transfer(client, alice, bob.wallet_id, '60.00')).status_code == 201
