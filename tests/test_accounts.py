from __future__ import annotations

import asyncio

from tests.helpers import API, deposit, funded_user, register, transfer, withdraw


async def test_open_a_second_currency_wallet(client):
    alice = await register(client, 'Alice')
    created = await client.post(f'{API}/accounts', headers=alice.headers, json={'currency': 'USD'})
    assert created.status_code == 201
    assert created.json()['balance'] == '0.00'

    wallets = (await client.get(f'{API}/accounts', headers=alice.headers)).json()
    assert [w['currency'] for w in wallets] == ['INR', 'USD']


async def test_one_wallet_per_currency_even_under_concurrency(client):
    alice = await register(client, 'Alice')
    responses = await asyncio.gather(
        *(client.post(f'{API}/accounts', headers=alice.headers, json={'currency': 'USD'}) for _ in range(5))
    )
    assert sorted(r.status_code for r in responses) == [201, 409, 409, 409, 409]
    assert all(r.json()['error'] == 'ACCOUNT_EXISTS' for r in responses if r.status_code == 409)


async def test_unsupported_currency_is_rejected(client):
    alice = await register(client, 'Alice')
    response = await client.post(f'{API}/accounts', headers=alice.headers, json={'currency': 'EUR'})
    assert response.status_code == 422


async def test_other_peoples_wallets_are_invisible(client):
    alice = await register(client, 'Alice')
    mallory = await register(client, 'Mallory')
    for path in [f'/accounts/{alice.wallet_id}', f'/accounts/{alice.wallet_id}/transactions']:
        response = await client.get(f'{API}{path}', headers=mallory.headers)
        assert response.status_code == 404
        assert response.json()['error'] == 'ACCOUNT_NOT_FOUND'
    assert (await client.get(f'{API}/accounts/not-a-uuid', headers=alice.headers)).status_code == 422


async def test_find_recipient_by_email(client):
    alice = await register(client, 'Alice')
    bob = await register(client, 'Bob')

    found = await client.get(f'{API}/recipients', params={'email': bob.email.upper()}, headers=alice.headers)
    assert found.status_code == 200
    assert found.json() == {'account_id': bob.wallet_id, 'name': 'Bob', 'currency': 'INR'}

    missing = await client.get(f'{API}/recipients', params={'email': 'nobody@example.com'}, headers=alice.headers)
    assert missing.status_code == 404
    no_usd = await client.get(f'{API}/recipients', params={'email': bob.email, 'currency': 'USD'}, headers=alice.headers)
    assert no_usd.status_code == 404


async def test_history_lists_entries_newest_first_with_counterparties(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    await transfer(client, alice, bob.wallet_id, '30.00', description='Rent share')
    await withdraw(client, alice, '20.00')

    page = (await client.get(f'{API}/accounts/{alice.wallet_id}/transactions', headers=alice.headers)).json()

    assert page['total'] == 3
    withdrawal, sent, topup = page['items']
    assert (withdrawal['type'], withdrawal['direction'], withdrawal['amount']) == ('withdrawal', 'debit', '20.00')
    assert withdrawal['counterparty']['name'] == 'Bank account'
    assert (sent['type'], sent['direction'], sent['amount']) == ('transfer', 'debit', '30.00')
    assert sent['counterparty'] == {'account_id': bob.wallet_id, 'name': 'Bob'}
    assert sent['description'] == 'Rent share'
    assert (topup['type'], topup['direction']) == ('deposit', 'credit')

    bobs = (await client.get(f'{API}/accounts/{bob.wallet_id}/transactions', headers=bob.headers)).json()
    [received] = bobs['items']
    assert received['direction'] == 'credit'
    assert received['counterparty'] == {'account_id': alice.wallet_id, 'name': 'Alice'}


async def test_history_pagination(client):
    alice = await register(client, 'Alice')
    for _ in range(5):
        await deposit(client, alice, '1.00')

    url = f'{API}/accounts/{alice.wallet_id}/transactions'
    first = (await client.get(url, params={'page_size': 2}, headers=alice.headers)).json()
    last = (await client.get(url, params={'page_size': 2, 'page': 3}, headers=alice.headers)).json()

    assert first['total'] == 5
    assert len(first['items']) == 2 and len(last['items']) == 1
    ids = {item['transaction_id'] for item in first['items']} | {item['transaction_id'] for item in last['items']}
    assert len(ids) == 3
    too_big = await client.get(f'{API}/accounts/{alice.wallet_id}/transactions', params={'page_size': 101}, headers=alice.headers)
    assert too_big.status_code == 422
