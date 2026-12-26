"""Health checks, metrics, request ids, rate limiting and the error format."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.config import settings
from app.main import app
from app.services import ledger, rate_limiter
from tests.helpers import API, deposit, register


async def test_health_and_readiness(client):
    assert (await client.get('/health')).json() == {'status': 'ok'}
    ready = await client.get('/ready')
    assert ready.status_code == 200
    assert ready.json()['database'] == 'ok'


async def test_metrics_are_exposed(client):
    alice = await register(client, 'Alice')
    await deposit(client, alice, '5.00')
    body = (await client.get('/metrics')).text
    assert 'ledger_transactions_total{outcome="created",type="deposit"}' in body
    assert 'http_request_duration_seconds_bucket' in body
    assert 'route="/api/v1/deposits"' in body


async def test_every_response_carries_a_request_id(client):
    response = await client.get('/health')
    assert response.headers['X-Request-ID']
    echoed = await client.get('/health', headers={'X-Request-ID': 'trace-123'})
    assert echoed.headers['X-Request-ID'] == 'trace-123'


async def test_errors_have_one_shape(client):
    response = await client.get(f'{API}/no-such-route')
    assert response.status_code == 404
    body = response.json()
    assert set(body) == {'error', 'message', 'request_id'}
    assert body['request_id'] == response.headers['X-Request-ID']


async def test_unexpected_errors_return_a_clean_500(client, monkeypatch):
    alice = await register(client, 'Alice')

    async def explode(*args, **kwargs):
        raise RuntimeError('secret internal detail')

    monkeypatch.setattr(ledger, 'deposit', explode)
    response = await deposit(client, alice, '5.00')

    assert response.status_code == 500
    assert response.json()['error'] == 'INTERNAL_ERROR'
    assert 'secret internal detail' not in response.text


@pytest.fixture
def rate_limits(monkeypatch):
    monkeypatch.setattr(settings, 'rate_limit_enabled', True)
    monkeypatch.setattr(settings, 'rate_limit_mutations_per_minute', 3)
    monkeypatch.setattr(settings, 'rate_limit_logins_per_minute', 2)
    monkeypatch.setattr(settings, 'rate_limit_logins_per_account_per_minute', 3)
    monkeypatch.setattr(settings, 'rate_limit_signups_per_minute', 2)
    # Stop the limiter's clock, so no test can straddle two one-minute windows.
    monkeypatch.setattr(rate_limiter, 'time', SimpleNamespace(time=lambda: 1_000_000_000.0))


async def test_mutations_are_rate_limited_per_user(client, rate_limits):
    alice = await register(client, 'Alice')
    bob = await register(client, 'Bob')

    statuses = [(await deposit(client, alice, '1.00')).status_code for _ in range(4)]
    assert statuses == [201, 201, 201, 429]
    limited = await deposit(client, alice, '1.00')
    assert limited.json()['error'] == 'RATE_LIMITED'
    assert int(limited.headers['Retry-After']) >= 1
    # Bob has his own budget.
    assert (await deposit(client, bob, '1.00')).status_code == 201


async def test_login_attempts_are_rate_limited(client, rate_limits):
    body = {'email': 'ghost@example.com', 'password': 'guess guess'}
    statuses = [(await client.post(f'{API}/auth/login', json=body)).status_code for _ in range(3)]
    assert statuses == [401, 401, 429]


async def post_from(ip: str, path: str, body: dict[str, str]) -> httpx.Response:
    """The same request, arriving from a different client address."""
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as http:
        return await http.post(f'{API}{path}', json=body)


async def test_one_account_is_protected_from_guesses_spread_over_many_addresses(client, rate_limits):
    """No single address reaches its own limit, so only the per-account limit can stop this."""
    alice = await register(client, 'Alice')  # signs in once: 1 of the account's 3 attempts
    for email in (alice.email, 'ghost@example.com'):
        used = 1 if email == alice.email else 0
        statuses = [
            (await post_from(f'10.0.0.{i}', '/auth/login', {'email': email, 'password': 'a wrong guess'})).status_code
            for i in range(5)
        ]
        # An unknown email is limited exactly like a real one, so 429 does not reveal who is registered.
        assert statuses == [401] * (3 - used) + [429] * (2 + used), email

    # Changing the case of the email does not start a new count.
    shouted = await post_from('10.0.0.99', '/auth/login', {'email': alice.email.upper(), 'password': 'a wrong guess'})
    assert shouted.status_code == 429


async def test_signups_are_rate_limited_per_address(client, rate_limits):
    def new_user(i: int) -> dict[str, str]:
        return {'email': f'new{i}@example.com', 'name': 'New', 'password': 'long enough'}

    statuses = [(await post_from('10.0.0.1', '/auth/register', new_user(i))).status_code for i in range(3)]
    assert statuses == [201, 201, 429]
    # Someone at another address can still sign up.
    assert (await post_from('10.0.0.2', '/auth/register', new_user(3))).status_code == 201
