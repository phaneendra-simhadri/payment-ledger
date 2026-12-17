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

    assert page['next_cursor'] is None
    withdrawal, sent, topup = page['items']
    assert (withdrawal['type'], withdrawal['direction'], withdrawal['amount']) == ('withdrawal', 'debit', '20.00')
    assert withdrawal['counterparty']['name'] == 'Bank account'
    assert withdrawal['status'] == 'pending' and withdrawal['payout_id'] is not None
    assert (sent['type'], sent['direction'], sent['amount']) == ('transfer', 'debit', '30.00')
    assert sent['counterparty'] == {'account_id': bob.wallet_id, 'name': 'Bob'}
    assert sent['description'] == 'Rent share'
    assert (sent['status'], sent['payout_id']) == ('completed', None)
    assert (topup['type'], topup['direction']) == ('deposit', 'credit')

    bobs = (await client.get(f'{API}/accounts/{bob.wallet_id}/transactions', headers=bob.headers)).json()
    [received] = bobs['items']
    assert received['direction'] == 'credit'
    assert received['counterparty'] == {'account_id': alice.wallet_id, 'name': 'Alice'}


async def test_history_shows_running_balance_like_a_bank_statement(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    await transfer(client, alice, bob.wallet_id, '30.00')
    await withdraw(client, alice, '20.25')
    await deposit(client, alice, '5.00')

    page = (await client.get(f'{API}/accounts/{alice.wallet_id}/transactions', headers=alice.headers)).json()

    assert [item['balance_after'] for item in page['items']] == ['54.75', '49.75', '70.00', '100.00']
    bobs = (await client.get(f'{API}/accounts/{bob.wallet_id}/transactions', headers=bob.headers)).json()
    assert bobs['items'][0]['balance_after'] == '30.00'


async def test_transfer_response_does_not_reveal_the_recipients_balance(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await funded_user(client, 'Bob', '5000.00')
    body = (await transfer(client, alice, bob.wallet_id, '1.00')).json()
    assert all(set(entry) == {'account_id', 'direction', 'amount'} for entry in body['entries'])
    assert '5001.00' not in str(body)


async def test_history_cursor_pagination_walks_every_entry_exactly_once(client):
    alice = await register(client, 'Alice')
    for cents in range(1, 8):
        await deposit(client, alice, f'0.0{cents}')

    url = f'{API}/accounts/{alice.wallet_id}/transactions'
    seen, cursor, pages = [], None, 0
    while True:
        params = {'limit': 3} | ({'cursor': cursor} if cursor else {})
        page = (await client.get(url, params=params, headers=alice.headers)).json()
        seen += [item['amount'] for item in page['items']]
        pages += 1
        cursor = page['next_cursor']
        if cursor is None:
            break

    assert pages == 3
    assert seen == [f'0.0{cents}' for cents in range(7, 0, -1)]  # newest first, none twice, none missing


async def test_entries_added_while_paging_do_not_shift_older_pages(client):
    """The weakness of OFFSET paging: a new entry pushes everything down and page 2 repeats an item."""
    alice = await register(client, 'Alice')
    for _ in range(4):
        await deposit(client, alice, '1.00')
    url = f'{API}/accounts/{alice.wallet_id}/transactions'
    first = (await client.get(url, params={'limit': 2}, headers=alice.headers)).json()

    await deposit(client, alice, '9.00')  # arrives between page 1 and page 2

    second = (await client.get(url, params={'limit': 2, 'cursor': first['next_cursor']}, headers=alice.headers)).json()
    first_ids = {item['transaction_id'] for item in first['items']}
    second_ids = {item['transaction_id'] for item in second['items']}
    assert len(second_ids) == 2 and not first_ids & second_ids
    assert second['next_cursor'] is None


async def test_history_rejects_bad_cursors_and_limits(client):
    alice = await register(client, 'Alice')
    url = f'{API}/accounts/{alice.wallet_id}/transactions'
    for cursor in ('not-base64!', 'eyJzZXEiOiAieCJ9', 'e30', 'eyJzZXEiOiAtMX0'):  # garbage, {"seq":"x"}, {}, {"seq":-1}
        response = await client.get(url, params={'cursor': cursor}, headers=alice.headers)
        assert response.status_code == 400, cursor
        assert response.json()['error'] == 'INVALID_CURSOR'
    too_big = await client.get(url, params={'limit': 101}, headers=alice.headers)
    assert too_big.status_code == 422
