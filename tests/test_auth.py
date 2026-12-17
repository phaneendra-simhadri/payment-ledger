from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt

from app.config import settings
from tests.helpers import API, register


async def test_register_creates_user_with_an_empty_inr_wallet(client):
    response = await client.post(
        f'{API}/auth/register', json={'email': 'Alice@Example.com', 'name': 'Alice', 'password': 'long enough'}
    )
    assert response.status_code == 201
    assert response.json()['email'] == 'alice@example.com'  # normalised
    assert 'password' not in response.text and 'hash' not in response.text

    login = await client.post(f'{API}/auth/login', json={'email': 'alice@example.com', 'password': 'long enough'})
    headers = {'Authorization': f"Bearer {login.json()['access_token']}"}
    [wallet] = (await client.get(f'{API}/accounts', headers=headers)).json()
    assert wallet['currency'] == 'INR'
    assert wallet['balance'] == '0.00'


async def test_email_is_unique_regardless_of_case(client):
    body = {'email': 'bob@example.com', 'name': 'Bob', 'password': 'long enough'}
    assert (await client.post(f'{API}/auth/register', json=body)).status_code == 201
    duplicate = await client.post(f'{API}/auth/register', json={**body, 'email': 'BOB@example.com'})
    assert duplicate.status_code == 409
    assert duplicate.json()['error'] == 'EMAIL_TAKEN'


async def test_weak_or_oversized_passwords_are_rejected(client):
    for password in ['short', 'x' * 73]:
        response = await client.post(f'{API}/auth/register', json={'email': 'c@example.com', 'name': 'C', 'password': password})
        assert response.status_code == 422


async def test_wrong_password_and_unknown_email_look_the_same(client):
    alice = await register(client, 'Alice')
    wrong_password = await client.post(f'{API}/auth/login', json={'email': alice.email, 'password': 'nope nope nope'})
    unknown_email = await client.post(f'{API}/auth/login', json={'email': 'ghost@example.com', 'password': 'nope nope nope'})
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json()['message'] == unknown_email.json()['message']


async def test_me_returns_the_current_user(client):
    alice = await register(client, 'Alice')
    response = await client.get(f'{API}/auth/me', headers=alice.headers)
    assert response.status_code == 200
    assert response.json()['email'] == alice.email


async def test_missing_forged_and_expired_tokens_are_rejected(client):
    alice = await register(client, 'Alice')
    user_id = (await client.get(f'{API}/auth/me', headers=alice.headers)).json()['user_id']

    in_an_hour = datetime.now(UTC) + timedelta(hours=1)
    a_second_ago = datetime.now(UTC) - timedelta(seconds=1)
    forged = jwt.encode({'sub': user_id, 'exp': in_an_hour}, 'attacker-secret', algorithm='HS256')
    expired = jwt.encode({'sub': user_id, 'exp': a_second_ago}, settings.jwt_secret, algorithm='HS256')
    unsigned = jwt.encode({'sub': user_id, 'exp': in_an_hour}, None, algorithm='none')

    assert (await client.get(f'{API}/auth/me')).status_code == 401
    for token in [forged, expired, unsigned, 'not.a.token']:
        response = await client.get(f'{API}/auth/me', headers={'Authorization': f'Bearer {token}'})
        assert response.status_code == 401, token
    expired_response = await client.get(f'{API}/auth/me', headers={'Authorization': f'Bearer {expired}'})
    assert expired_response.json()['message'] == 'Access token has expired'
