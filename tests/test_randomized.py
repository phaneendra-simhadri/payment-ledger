"""A randomized, concurrent workload checked against a model simple enough to be obviously right.

The model is a dictionary of balances. Each request that the API accepts applies its effect to
the model; each refusal must be a legitimate one (insufficient funds). The order in which
concurrent requests run is unpredictable, but sums are not: once everything has finished,
every wallet must hold exactly what the model says, and every independent check must pass.

Each seed is a different, reproducible workload. A failure prints its seed, so it can be re-run.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from dataclasses import dataclass
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.database import SessionLocal
from app.jobs.reconciliation import run_reconciliation
from tests.helpers import API, balance, fail, funded_user, ledger_balance, settle, system_balance, with_key

START = Decimal('300.00')
ROUNDS = 3
OPERATIONS_PER_ROUND = 60


@dataclass
class Op:
    kind: str
    sender: int
    recipient: int
    amount: Decimal
    key: str


def random_amount(rng: random.Random) -> Decimal:
    return Decimal(rng.randint(100, 15_000)) / 100  # 1.00 .. 150.00


def plan_round(rng: random.Random, users: int) -> list[Op]:
    ops = []
    for _ in range(OPERATIONS_PER_ROUND):
        kind = rng.choices(['transfer', 'withdraw', 'deposit', 'double_click'], weights=[55, 15, 15, 15])[0]
        sender, recipient = rng.sample(range(users), 2)
        ops.append(Op(kind, sender, recipient, random_amount(rng), str(uuid.uuid4())))
    return ops


@pytest.mark.parametrize('seed', [7, 2024, 31337])
async def test_random_concurrent_workload_matches_the_model(client, seed):
    rng = random.Random(seed)
    users = [await funded_user(client, f'User{i}', str(START)) for i in range(6)]
    model = [START] * len(users)
    pending_payouts: dict[str, tuple[int, Decimal]] = {}
    accepted = 0

    async def post(op: Op, key: str):
        user = users[op.sender]
        if op.kind == 'deposit':
            path, body = 'deposits', {'account_id': user.wallet_id}
        elif op.kind == 'withdraw':
            path, body = 'withdrawals', {'account_id': user.wallet_id}
        else:
            path, body = 'transfers', {'from_account_id': user.wallet_id, 'to_account_id': users[op.recipient].wallet_id}
        body |= {'amount': str(op.amount), 'currency': 'INR'}
        return await client.post(f'{API}/{path}', headers=with_key(user, key), json=body)

    async def run(op: Op) -> None:
        nonlocal accepted
        if op.kind == 'double_click':  # the same transfer sent twice at once, with one key
            first, second = await asyncio.gather(post(op, op.key), post(op, op.key))
            codes = sorted([first.status_code, second.status_code])
            # [201, 422] is legitimate: a refusal stores nothing, so if money arrived between
            # the two attempts, the later one can succeed. The reverse can never happen: once
            # one attempt succeeds, the other finds its key (before or after the lock) and replays.
            assert codes in ([201, 201], [201, 422], [422, 422]), (seed, codes, first.text, second.text)
            if codes == [201, 201]:
                assert first.json()['transaction_id'] == second.json()['transaction_id'], seed
                assert {first.headers['Idempotent-Replayed'], second.headers['Idempotent-Replayed']} == {'true', 'false'}
            response = first if first.status_code == 201 else second
        else:
            response = await post(op, op.key)

        if response.status_code == 422:
            assert response.json()['error'] == 'INSUFFICIENT_FUNDS', (seed, response.text)
            return
        assert response.status_code == 201, (seed, response.status_code, response.text)
        accepted += 1
        if op.kind == 'deposit':
            model[op.sender] += op.amount
        elif op.kind == 'withdraw':
            model[op.sender] -= op.amount
            pending_payouts[response.json()['payout']['payout_id']] = (op.sender, op.amount)
        else:
            model[op.sender] -= op.amount
            model[op.recipient] += op.amount

    for _ in range(ROUNDS):
        await asyncio.gather(*(run(op) for op in plan_round(rng, len(users))))

        # The bank answers some of the payouts, settling most and returning a few, while the
        # next round is planned. Each answer arrives twice, as real bank callbacks sometimes do.
        answered = [pid for pid in pending_payouts if rng.random() < 0.7]
        outcomes = {pid: rng.choice(['settled', 'settled', 'settled', 'failed']) for pid in answered}
        responses = await asyncio.gather(*(
            (settle(client, pid) if outcomes[pid] == 'settled' else fail(client, pid))
            for pid in answered for _ in range(2)
        ))
        assert all(r.status_code == 200 for r in responses), seed
        for pid in answered:
            owner, amount = pending_payouts.pop(pid)
            if outcomes[pid] == 'failed':
                model[owner] += amount  # returned to the wallet

    # Everything the API says agrees with the model...
    for index, user in enumerate(users):
        assert await balance(client, user) == model[index], (seed, index)
        assert await ledger_balance(user.wallet_id) == model[index], (seed, index)
        assert model[index] >= 0
    # ...money in flight is exactly the payouts still pending...
    assert await system_balance('payout_clearing') == sum((a for _, a in pending_payouts.values()), Decimal(0))
    # ...nothing was written twice...
    async with SessionLocal() as session:
        user_transactions = await session.scalar(
            text("SELECT COUNT(*) FROM transactions WHERE type IN ('deposit', 'withdrawal', 'transfer')")
        )
    assert user_transactions == len(users) + accepted, seed  # the initial top-ups plus every accepted request
    # ...and the independent audit agrees.
    async with SessionLocal() as session:
        report = await run_reconciliation(session)
    assert report.status == 'ok', (seed, report.details)
