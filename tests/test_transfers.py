"""Deposits, withdrawals and transfers: the happy paths and every way they can be refused."""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.helpers import API, balance, deposit, funded_user, ledger_balance, register, transfer, with_key, withdraw


async def test_deposit_credits_wallet_and_debits_the_bank(client):
    alice = await register(client, 'Alice')
    response = await deposit(client, alice, '250.00')

    assert response.status_code == 201, response.text
    body = response.json()
    assert body['type'] == 'deposit'
    assert body['amount'] == '250.00'
    debit, credit = body['entries']
    assert debit['direction'] == 'debit' and debit['account_id'] != alice.wallet_id  # the system bank
    assert credit == {'account_id': alice.wallet_id, 'direction': 'credit', 'amount': '250.00'}
    assert await balance(client, alice) == Decimal('250.00')


async def test_transfer_moves_money_with_two_balanced_entries(client):
    alice = await funded_user(client, 'Alice', '200.00')
    bob = await register(client, 'Bob')

    response = await transfer(client, alice, bob.wallet_id, '50.25', description='Dinner')

    assert response.status_code == 201, response.text
    body = response.json()
    assert body['description'] == 'Dinner'
    assert body['entries'] == [
        {'account_id': alice.wallet_id, 'direction': 'debit', 'amount': '50.25'},
        {'account_id': bob.wallet_id, 'direction': 'credit', 'amount': '50.25'},
    ]
    assert await balance(client, alice) == Decimal('149.75')
    assert await balance(client, bob) == Decimal('50.25')
    # The cached balance agrees with the ledger.
    assert await ledger_balance(alice.wallet_id) == Decimal('149.75')
    assert await ledger_balance(bob.wallet_id) == Decimal('50.25')


async def test_withdrawal_debits_wallet(client):
    alice = await funded_user(client, 'Alice', '100.00')
    response = await withdraw(client, alice, '40.00')
    assert response.status_code == 201, response.text
    assert await balance(client, alice) == Decimal('60.00')


async def test_whole_balance_can_be_spent_but_not_a_paisa_more(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')

    over = await transfer(client, alice, bob.wallet_id, '100.01')
    assert over.status_code == 422
    assert over.json()['error'] == 'INSUFFICIENT_FUNDS'

    exact = await transfer(client, alice, bob.wallet_id, '100.00')
    assert exact.status_code == 201
    assert await balance(client, alice) == Decimal('0.00')


async def test_insufficient_funds_on_withdrawal(client):
    alice = await funded_user(client, 'Alice', '10.00')
    response = await withdraw(client, alice, '10.50')
    assert response.status_code == 422
    assert response.json()['error'] == 'INSUFFICIENT_FUNDS'
    assert await balance(client, alice) == Decimal('10.00')


async def test_transfer_to_same_account_is_rejected(client):
    alice = await funded_user(client, 'Alice', '10.00')
    response = await transfer(client, alice, alice.wallet_id, '1.00')
    assert response.status_code == 422
    assert response.json()['error'] == 'SAME_ACCOUNT'


async def test_transfer_across_currencies_is_rejected(client):
    alice = await funded_user(client, 'Alice', '10.00')
    bob = await register(client, 'Bob')
    usd = await client.post(f'{API}/accounts', headers=bob.headers, json={'currency': 'USD'})
    assert usd.status_code == 201

    response = await transfer(client, alice, usd.json()['account_id'], '1.00')
    assert response.status_code == 422
    assert response.json()['error'] == 'CURRENCY_MISMATCH'

    # Declaring USD while sending from an INR wallet is also a mismatch.
    response = await transfer(client, alice, bob.wallet_id, '1.00', currency='USD')
    assert response.status_code == 422
    assert response.json()['error'] == 'CURRENCY_MISMATCH'


async def test_transfer_to_unknown_account_is_404(client):
    alice = await funded_user(client, 'Alice', '10.00')
    response = await transfer(client, alice, '00000000-0000-4000-8000-000000000000', '1.00')
    assert response.status_code == 404
    assert response.json()['error'] == 'RECIPIENT_NOT_FOUND'


async def test_cannot_transfer_into_the_system_bank_account(client):
    alice = await funded_user(client, 'Alice', '10.00')
    bank_id = (await deposit(client, alice, '1.00')).json()['entries'][0]['account_id']
    response = await transfer(client, alice, bank_id, '1.00')
    assert response.status_code == 404
    assert response.json()['error'] == 'RECIPIENT_NOT_FOUND'


async def test_cannot_spend_from_someone_elses_wallet(client):
    alice = await funded_user(client, 'Alice', '100.00')
    mallory = await register(client, 'Mallory')

    stolen = await client.post(
        f'{API}/transfers', headers=with_key(mallory),
        json={'from_account_id': alice.wallet_id, 'to_account_id': mallory.wallet_id, 'amount': '50.00', 'currency': 'INR'},
    )
    assert stolen.status_code == 404  # indistinguishable from a wallet that does not exist
    assert stolen.json()['error'] == 'ACCOUNT_NOT_FOUND'

    withdrawn = await client.post(
        f'{API}/withdrawals', headers=with_key(mallory),
        json={'account_id': alice.wallet_id, 'amount': '50.00', 'currency': 'INR'},
    )
    assert withdrawn.status_code == 404
    assert await balance(client, alice) == Decimal('100.00')


async def test_cannot_deposit_into_someone_elses_wallet(client):
    alice = await register(client, 'Alice')
    mallory = await register(client, 'Mallory')
    response = await client.post(
        f'{API}/deposits', headers=with_key(mallory),
        json={'account_id': alice.wallet_id, 'amount': '5.00', 'currency': 'INR'},
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    'amount',
    ['0', '0.00', '-5', '1.001', 'abc', '', '1e3', '01.00', ' 5', '1,000', '1000000.01', 10, 10.5, None],
)
async def test_invalid_amounts_are_rejected(client, amount):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    response = await client.post(
        f'{API}/transfers', headers=with_key(alice),
        json={'from_account_id': alice.wallet_id, 'to_account_id': bob.wallet_id, 'amount': amount, 'currency': 'INR'},
    )
    assert response.status_code == 422, response.text
    assert response.json()['error'] == 'VALIDATION_ERROR'


async def test_amount_without_decimals_is_accepted(client):
    alice = await register(client, 'Alice')
    response = await deposit(client, alice, '75')
    assert response.status_code == 201
    assert response.json()['amount'] == '75.00'


async def test_unknown_fields_and_bad_ids_are_rejected(client):
    alice = await funded_user(client, 'Alice', '10.00')
    extra = await client.post(
        f'{API}/deposits', headers=with_key(alice),
        json={'account_id': alice.wallet_id, 'amount': '1.00', 'currency': 'INR', 'fee': '0'},
    )
    assert extra.status_code == 422
    bad_id = await client.post(
        f'{API}/deposits', headers=with_key(alice), json={'account_id': 'not-a-uuid', 'amount': '1.00', 'currency': 'INR'},
    )
    assert bad_id.status_code == 422
    unsupported = await client.post(
        f'{API}/deposits', headers=with_key(alice), json={'account_id': alice.wallet_id, 'amount': '1.00', 'currency': 'EUR'},
    )
    assert unsupported.status_code == 422


async def test_money_endpoints_require_authentication(client):
    response = await client.post(f'{API}/transfers', json={}, headers={'Idempotency-Key': 'k1'})
    assert response.status_code == 401
    assert response.json()['error'] == 'UNAUTHORIZED'
