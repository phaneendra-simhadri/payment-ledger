"""Idempotency: a retried request must never move money twice."""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from decimal import Decimal

from tests.helpers import API, balance, count, deposit, funded_user, register, transfer, with_key, withdraw


async def test_key_is_required(client):
    alice = await register(client, 'Alice')
    response = await client.post(
        f'{API}/deposits', headers=alice.headers,
        json={'account_id': alice.wallet_id, 'amount': '1.00', 'currency': 'INR'},
    )
    assert response.status_code == 400
    assert response.json()['error'] == 'IDEMPOTENCY_KEY_REQUIRED'


async def test_malformed_key_is_rejected(client):
    alice = await register(client, 'Alice')
    for bad_key in ['has spaces', 'x' * 65, 'semi;colon', '<script>']:
        response = await client.post(
            f'{API}/deposits', headers={**alice.headers, 'Idempotency-Key': bad_key},
            json={'account_id': alice.wallet_id, 'amount': '1.00', 'currency': 'INR'},
        )
        assert response.status_code == 400, bad_key
        assert response.json()['error'] == 'IDEMPOTENCY_KEY_INVALID'


async def test_retry_returns_original_result_and_moves_money_once(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    key = str(uuid.uuid4())

    first = await transfer(client, alice, bob.wallet_id, '30.00', key=key)
    retry = await transfer(client, alice, bob.wallet_id, '30.00', key=key)

    assert first.status_code == retry.status_code == 201
    assert first.headers['Idempotent-Replayed'] == 'false'
    assert retry.headers['Idempotent-Replayed'] == 'true'
    assert retry.json() == first.json()
    assert await balance(client, alice) == Decimal('70.00')
    assert await balance(client, bob) == Decimal('30.00')


async def test_equivalent_amount_formats_count_as_the_same_request(client):
    alice = await register(client, 'Alice')
    first = await deposit(client, alice, '50', key='topup-1')
    retry = await deposit(client, alice, '50.00', key='topup-1')
    assert retry.headers['Idempotent-Replayed'] == 'true'
    assert retry.json()['transaction_id'] == first.json()['transaction_id']


async def test_same_key_with_different_request_is_a_conflict(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')

    assert (await transfer(client, alice, bob.wallet_id, '10.00', key='k-1')).status_code == 201
    conflict = await transfer(client, alice, bob.wallet_id, '99.00', key='k-1')

    assert conflict.status_code == 409
    assert conflict.json()['error'] == 'IDEMPOTENCY_KEY_REUSED'
    assert await balance(client, alice) == Decimal('90.00')


async def test_same_key_on_a_different_endpoint_is_a_conflict(client):
    alice = await funded_user(client, 'Alice', '100.00')
    assert (await deposit(client, alice, '10.00', key='shared')).status_code == 201
    response = await withdraw(client, alice, '10.00', key='shared')
    assert response.status_code == 409


async def test_keys_are_scoped_per_user(client):
    """Another user's key must neither replay nor block my request, nor leak their transaction."""
    alice = await register(client, 'Alice')
    bob = await register(client, 'Bob')

    alices = await deposit(client, alice, '10.00', key='order-1')
    bobs = await deposit(client, bob, '10.00', key='order-1')

    assert bobs.status_code == 201
    assert bobs.headers['Idempotent-Replayed'] == 'false'
    assert bobs.json()['transaction_id'] != alices.json()['transaction_id']
    assert await balance(client, bob) == Decimal('10.00')


async def test_a_refused_request_can_be_retried_with_the_same_key(client):
    """Nothing is stored for a request that moved no money, so a later retry is evaluated afresh."""
    alice = await register(client, 'Alice')
    bob = await register(client, 'Bob')

    refused = await transfer(client, alice, bob.wallet_id, '20.00', key='pay-bob')
    assert refused.status_code == 422

    await deposit(client, alice, '20.00')
    retried = await transfer(client, alice, bob.wallet_id, '20.00', key='pay-bob')
    assert retried.status_code == 201
    assert retried.headers['Idempotent-Replayed'] == 'false'


async def test_concurrent_duplicates_create_exactly_one_transaction(client):
    """A client that fires the same request 20 times at once (double clicks, retry storms)."""
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    before = await count('transactions')

    responses = await asyncio.gather(*(transfer(client, alice, bob.wallet_id, '25.00', key='once') for _ in range(20)))

    assert {r.status_code for r in responses} == {201}
    assert len({r.json()['transaction_id'] for r in responses}) == 1
    assert Counter(r.headers['Idempotent-Replayed'] for r in responses) == {'false': 1, 'true': 19}
    assert await count('transactions') == before + 1
    assert await balance(client, alice) == Decimal('75.00')


async def test_concurrent_duplicates_that_spend_everything_all_get_the_original_result(client):
    """The first copy empties the wallet. The other copies must replay it, not answer
    "insufficient funds". This is why the key is checked again after the row lock is taken."""
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')

    responses = await asyncio.gather(*(transfer(client, alice, bob.wallet_id, '100.00', key='all-in') for _ in range(10)))

    assert {r.status_code for r in responses} == {201}, [r.json() for r in responses]
    assert len({r.json()['transaction_id'] for r in responses}) == 1
    assert await balance(client, alice) == Decimal('0.00')


async def test_concurrent_reuse_for_different_requests_lets_exactly_one_through(client):
    alice = await funded_user(client, 'Alice', '1000.00')
    bob = await register(client, 'Bob')

    responses = await asyncio.gather(
        *(transfer(client, alice, bob.wallet_id, f'{amount}.00', key='contested') for amount in range(1, 11))
    )

    statuses = Counter(r.status_code for r in responses)
    assert statuses == {201: 1, 409: 9}, statuses
    winner = next(r for r in responses if r.status_code == 201)
    assert await balance(client, bob) == Decimal(winner.json()['amount'])


async def test_concurrent_reuse_across_different_wallets_is_caught_by_the_unique_constraint(client):
    """Same key, two different source wallets: the requests do not share a row lock, so the
    UNIQUE (user, key) constraint is what stops the second one."""
    alice = await funded_user(client, 'Alice', '100.00')
    usd = await client.post(f'{API}/accounts', headers=alice.headers, json={'currency': 'USD'})
    usd_wallet = usd.json()['account_id']
    await client.post(
        f'{API}/deposits', headers=with_key(alice),
        json={'account_id': usd_wallet, 'amount': '100.00', 'currency': 'USD'},
    )

    async def withdraw_from(wallet: str, currency: str, key: str):
        return await client.post(
            f'{API}/withdrawals', headers=with_key(alice, key),
            json={'account_id': wallet, 'amount': '10.00', 'currency': currency},
        )

    for round_number in range(5):  # several rounds, so the two requests really do overlap
        key = f'same-key-{round_number}'
        responses = await asyncio.gather(withdraw_from(alice.wallet_id, 'INR', key), withdraw_from(usd_wallet, 'USD', key))
        assert sorted(r.status_code for r in responses) == [201, 409]

    inr = await client.get(f'{API}/accounts/{alice.wallet_id}', headers=alice.headers)
    usd_after = await client.get(f'{API}/accounts/{usd_wallet}', headers=alice.headers)
    total_left = Decimal(inr.json()['balance']) + Decimal(usd_after.json()['balance'])
    assert total_left == Decimal('150.00')  # 200 deposited, 5 withdrawals of 10 went through
