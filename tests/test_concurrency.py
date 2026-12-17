"""Concurrency: many requests hitting the same wallets at the same moment.

Every request here runs in its own database transaction on its own pooled connection, all
started together with asyncio.gather. That is real contention on real PostgreSQL row locks,
not requests sent one after another.
"""

from __future__ import annotations

import asyncio
import random
from collections import Counter
from decimal import Decimal

from app.database import SessionLocal
from app.jobs.reconciliation import run_reconciliation
from tests.helpers import balance, deposit, funded_user, ledger_balance, register, transfer, withdraw


async def test_concurrent_transfers_never_overdraw(client):
    """100 simultaneous transfers of 10 from a wallet holding 500: exactly 50 can succeed."""
    alice = await funded_user(client, 'Alice', '500.00')
    bob = await register(client, 'Bob')

    responses = await asyncio.gather(*(transfer(client, alice, bob.wallet_id, '10.00') for _ in range(100)))

    statuses = Counter(response.status_code for response in responses)
    assert statuses == {201: 50, 422: 50}, statuses
    assert all(r.json()['error'] == 'INSUFFICIENT_FUNDS' for r in responses if r.status_code == 422)
    assert await balance(client, alice) == Decimal('0.00')
    assert await balance(client, bob) == Decimal('500.00')
    assert await ledger_balance(alice.wallet_id) == Decimal('0.00')
    assert await ledger_balance(bob.wallet_id) == Decimal('500.00')


async def test_opposite_direction_transfers_do_not_deadlock(client):
    """A->B and B->A at the same time is the classic deadlock. Ordered locking prevents it."""
    alice = await funded_user(client, 'Alice', '1000.00')
    bob = await funded_user(client, 'Bob', '1000.00')

    requests = [transfer(client, alice, bob.wallet_id, '1.00') for _ in range(100)]
    requests += [transfer(client, bob, alice.wallet_id, '1.00') for _ in range(100)]
    random.shuffle(requests)
    responses = await asyncio.gather(*requests)

    # A deadlock would surface as a 500 (PostgreSQL aborts one of the two transactions).
    assert Counter(r.status_code for r in responses) == {201: 200}
    assert await balance(client, alice) == Decimal('1000.00')
    assert await balance(client, bob) == Decimal('1000.00')


async def test_random_transfer_storm_conserves_money(client):
    """300 random transfers between 8 wallets at once. Money is moved, never created or lost."""
    random.seed(7)
    users = [await funded_user(client, f'User{i}', '1000.00') for i in range(8)]

    def random_transfer():
        sender, recipient = random.sample(users, 2)
        return transfer(client, sender, recipient.wallet_id, f'{random.randint(1, 400)}.{random.randint(0, 99):02d}')

    responses = await asyncio.gather(*(random_transfer() for _ in range(300)))

    statuses = Counter(r.status_code for r in responses)
    assert set(statuses) <= {201, 422}, statuses  # success or insufficient funds, nothing else
    assert statuses[201] > 0

    balances = [await balance(client, user) for user in users]
    assert sum(balances) == Decimal('8000.00')
    assert all(value >= 0 for value in balances)
    for user, cached in zip(users, balances, strict=True):
        assert await ledger_balance(user.wallet_id) == cached

    async with SessionLocal() as session:
        report = await run_reconciliation(session)
    assert report.status == 'ok', report.details


async def test_concurrent_withdrawals_only_one_succeeds(client):
    alice = await funded_user(client, 'Alice', '100.00')

    responses = await asyncio.gather(*(withdraw(client, alice, '60.00') for _ in range(10)))

    assert Counter(r.status_code for r in responses) == {201: 1, 422: 9}
    assert await balance(client, alice) == Decimal('40.00')


async def test_deposits_and_spending_interleave_correctly(client):
    """Deposits and transfers on the same wallet at once: the final balance is exact."""
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')

    requests = [deposit(client, alice, '5.00') for _ in range(40)]
    requests += [transfer(client, alice, bob.wallet_id, '5.00') for _ in range(40)]
    random.shuffle(requests)
    responses = await asyncio.gather(*requests)

    # 100 + 40*5 = 300 available in total, so all 40 transfers (200) always fit, in any order.
    assert Counter(r.status_code for r in responses) == {201: 80}
    assert await balance(client, alice) == Decimal('100.00')
    assert await balance(client, bob) == Decimal('200.00')
