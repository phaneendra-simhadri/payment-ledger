"""Payouts: a withdrawal is only finished when the bank settles it, or returns it."""

from __future__ import annotations

import asyncio
from decimal import Decimal

from sqlalchemy import select, text

from app.config import settings
from app.database import SessionLocal
from app.jobs.reconciliation import run_reconciliation
from app.models import WebhookDelivery
from app.workers.bank_simulator import answer_due_payouts, bank_decision
from tests.helpers import (
    ADMIN,
    API,
    balance,
    count,
    fail,
    funded_user,
    ledger_balance,
    register,
    settle,
    system_balance,
    with_key,
    withdraw,
)


async def event_types() -> list[str]:
    async with SessionLocal() as session:
        return list(await session.scalars(select(WebhookDelivery.event_type).order_by(WebhookDelivery.created_at)))


async def reconciles() -> bool:
    async with SessionLocal() as session:
        report = await run_reconciliation(session)
    return report.status == 'ok'


async def test_withdrawal_holds_money_in_clearing_until_the_bank_answers(client):
    alice = await funded_user(client, 'Alice', '100.00')

    response = await withdraw(client, alice, '40.00')

    assert response.status_code == 201
    body = response.json()
    assert body['type'] == 'withdrawal'
    payout = body['payout']
    assert (payout['status'], payout['amount'], payout['resolution_transaction_id']) == ('pending', '40.00', None)
    assert await balance(client, alice) == Decimal('60.00')  # gone from the wallet: cannot be spent twice
    assert await system_balance('payout_clearing') == Decimal('40.00')  # in flight
    assert await system_balance('system_bank') == Decimal('-100.00')  # has not left the platform yet
    assert await event_types() == ['deposit.completed', 'withdrawal.pending']
    assert await reconciles()


async def test_settled_payout_moves_money_out_of_the_platform(client):
    alice = await funded_user(client, 'Alice', '100.00')
    payout_id = (await withdraw(client, alice, '40.00')).json()['payout']['payout_id']

    response = await settle(client, payout_id)

    assert response.status_code == 200
    payout = response.json()
    assert payout['status'] == 'settled' and payout['resolved_at'] is not None
    assert payout['resolution_transaction_id'] is not None
    assert await balance(client, alice) == Decimal('60.00')
    assert await system_balance('payout_clearing') == Decimal('0.00')
    assert await system_balance('system_bank') == Decimal('-60.00')  # only 60 is still held for users
    assert (await event_types())[-1] == 'withdrawal.settled'
    assert await reconciles()


async def test_failed_payout_returns_the_money_to_the_wallet(client):
    alice = await funded_user(client, 'Alice', '100.00')
    payout_id = (await withdraw(client, alice, '40.00')).json()['payout']['payout_id']

    response = await fail(client, payout_id, 'Beneficiary account closed')

    assert response.status_code == 200
    assert (response.json()['status'], response.json()['failure_reason']) == ('failed', 'Beneficiary account closed')
    assert await balance(client, alice) == Decimal('100.00')
    assert await ledger_balance(alice.wallet_id) == Decimal('100.00')
    assert await system_balance('payout_clearing') == Decimal('0.00')
    assert (await event_types())[-1] == 'withdrawal.failed'

    # The statement tells the whole story: out, then back in, with running balances.
    history = (await client.get(f'{API}/accounts/{alice.wallet_id}/transactions', headers=alice.headers)).json()
    returned, withdrawn, _ = history['items']
    assert (returned['type'], returned['direction'], returned['balance_after']) == ('payout_reversal', 'credit', '100.00')
    assert returned['description'] == 'Beneficiary account closed'
    assert (withdrawn['type'], withdrawn['status'], withdrawn['balance_after']) == ('withdrawal', 'failed', '60.00')

    # The returned money is really back: it can be spent in full.
    assert (await withdraw(client, alice, '100.00')).status_code == 201
    assert await reconciles()


async def test_resolving_twice_is_harmless_and_the_outcome_cannot_flip(client):
    alice = await funded_user(client, 'Alice', '100.00')
    settled_id = (await withdraw(client, alice, '10.00')).json()['payout']['payout_id']
    failed_id = (await withdraw(client, alice, '10.00')).json()['payout']['payout_id']
    first_settle = (await settle(client, settled_id)).json()
    await fail(client, failed_id)

    again = await settle(client, settled_id)
    assert again.status_code == 200 and again.json() == first_settle  # repeating is a no-op
    assert (await fail(client, failed_id)).status_code == 200

    flip_to_failed = await fail(client, settled_id)
    flip_to_settled = await settle(client, failed_id)
    assert flip_to_failed.status_code == flip_to_settled.status_code == 409
    assert flip_to_failed.json()['error'] == 'PAYOUT_ALREADY_RESOLVED'

    assert await count('transactions') == 1 + 2 + 2  # deposit, 2 withdrawals, 1 settlement, 1 reversal
    assert await balance(client, alice) == Decimal('90.00')
    assert await reconciles()


async def test_racing_settle_and_fail_resolve_a_payout_exactly_once(client):
    """The bank's report and an operator act on the same payout at the same moment."""
    alice = await funded_user(client, 'Alice', '100.00')
    payout_id = (await withdraw(client, alice, '25.00')).json()['payout']['payout_id']

    # Make the race certain rather than likely: hold the payout's row lock so all 20 requests
    # pile up behind it, then let them go at once.
    async with SessionLocal() as holder:
        await holder.execute(text('SELECT 1 FROM payouts WHERE id = :id FOR UPDATE'), {'id': payout_id})
        tasks = [
            asyncio.create_task(settle(client, payout_id) if i % 2 else fail(client, payout_id)) for i in range(20)
        ]
        await asyncio.sleep(0.5)
        assert not any(task.done() for task in tasks)  # all of them are waiting
        await holder.rollback()
    responses = await asyncio.gather(*tasks)

    winner = next(r.json()['status'] for r in responses if r.status_code == 200)
    for response in responses:
        # Everyone who asked for the winning outcome gets 200, everyone else 409. Nobody gets a 500.
        expected = 200 if (response.request.url.path.endswith('/settle')) == (winner == 'settled') else 409
        assert response.status_code == expected
    async with SessionLocal() as session:
        closing = await session.scalar(
            text("SELECT COUNT(*) FROM transactions WHERE type IN ('payout_settlement', 'payout_reversal')")
        )
    assert closing == 1
    assert await balance(client, alice) == (Decimal('75.00') if winner == 'settled' else Decimal('100.00'))
    assert await reconciles()


async def test_withdrawal_replay_shows_the_payouts_current_status(client):
    alice = await funded_user(client, 'Alice', '100.00')
    first = await withdraw(client, alice, '30.00', key='payout-retry')
    await settle(client, first.json()['payout']['payout_id'])

    retry = await withdraw(client, alice, '30.00', key='payout-retry')

    assert retry.status_code == 201
    assert retry.headers['Idempotent-Replayed'] == 'true'
    assert retry.json()['transaction_id'] == first.json()['transaction_id']
    assert retry.json()['payout']['status'] == 'settled'
    assert await balance(client, alice) == Decimal('70.00')


async def test_users_see_only_their_own_payouts(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    first = (await withdraw(client, alice, '10.00')).json()['payout']['payout_id']
    second = (await withdraw(client, alice, '20.00')).json()['payout']['payout_id']
    await settle(client, first)

    mine = (await client.get(f'{API}/payouts', headers=alice.headers)).json()
    pending = (await client.get(f'{API}/payouts', params={'status': 'pending'}, headers=alice.headers)).json()
    assert [p['payout_id'] for p in mine] == [second, first]  # newest first
    assert [p['payout_id'] for p in pending] == [second]
    assert (await client.get(f'{API}/payouts/{first}', headers=alice.headers)).json()['status'] == 'settled'

    assert (await client.get(f'{API}/payouts', headers=bob.headers)).json() == []
    assert (await client.get(f'{API}/payouts/{first}', headers=bob.headers)).status_code == 404


async def test_payout_admin_endpoints_need_the_admin_key_and_a_reason(client):
    alice = await funded_user(client, 'Alice', '100.00')
    payout_id = (await withdraw(client, alice, '10.00')).json()['payout']['payout_id']

    assert (await client.post(f'{API}/admin/payouts/{payout_id}/settle', headers=alice.headers)).status_code == 403
    no_reason = await client.post(f'{API}/admin/payouts/{payout_id}/fail', headers=ADMIN, json={'reason': ''})
    assert no_reason.status_code == 422
    unknown = await client.post(f'{API}/admin/payouts/00000000-0000-0000-0000-000000000000/settle', headers=ADMIN)
    assert unknown.status_code == 404
    queue = (await client.get(f'{API}/admin/payouts', headers=ADMIN)).json()
    assert [p['payout_id'] for p in queue] == [payout_id]


async def test_users_cannot_take_a_system_idempotency_key(client):
    """System keys contain '/', which the Idempotency-Key header refuses."""
    alice = await funded_user(client, 'Alice', '100.00')
    payout_id = (await withdraw(client, alice, '10.00')).json()['payout']['payout_id']
    squat = await client.post(
        f'{API}/deposits', headers=with_key(alice, f'sys/payout/{payout_id}/settle'),
        json={'account_id': alice.wallet_id, 'amount': '1.00', 'currency': 'INR'},
    )
    assert squat.status_code == 400
    assert (await settle(client, payout_id)).status_code == 200


def test_simulated_bank_returns_amounts_ending_in_13():
    assert bank_decision(Decimal('250.13'))[0] == 'failed'
    assert bank_decision(Decimal('0.13'))[0] == 'failed'
    assert bank_decision(Decimal('250.00'))[0] == 'settled'
    assert bank_decision(Decimal('13.00'))[0] == 'settled'
    assert bank_decision(Decimal('250.31'))[0] == 'settled'


async def test_simulated_bank_answers_each_payout_once_even_with_several_workers(client, monkeypatch):
    monkeypatch.setattr(settings, 'payout_settlement_delay_seconds', 0)
    alice = await funded_user(client, 'Alice', '1000.00')
    for amount in ('10.00', '20.00', '30.13', '40.00', '50.13'):
        assert (await withdraw(client, alice, amount)).status_code == 201

    resolved = await asyncio.gather(*(answer_due_payouts(SessionLocal) for _ in range(4)))

    assert sum(resolved) == 5  # four workers raced; each payout was resolved by exactly one
    assert await answer_due_payouts(SessionLocal) == 0
    payouts = (await client.get(f'{API}/payouts', headers=alice.headers)).json()
    assert sorted((p['amount'], p['status']) for p in payouts) == [
        ('10.00', 'settled'), ('20.00', 'settled'), ('30.13', 'failed'), ('40.00', 'settled'), ('50.13', 'failed'),
    ]
    assert await balance(client, alice) == Decimal('1000.00') - Decimal('70.00')  # the two .13 payouts came back
    assert await reconciles()


async def test_simulated_bank_waits_for_the_settlement_delay(client, monkeypatch):
    monkeypatch.setattr(settings, 'payout_settlement_delay_seconds', 3600)
    alice = await funded_user(client, 'Alice', '100.00')
    await withdraw(client, alice, '10.00')
    assert await answer_due_payouts(SessionLocal) == 0
