"""Health checks, metrics, request ids, rate limiting and the error format."""

from __future__ import annotations

import pytest

from app.config import settings
from app.services import ledger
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
