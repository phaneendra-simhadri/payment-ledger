"""Webhooks: the transactional outbox, signed delivery, retries with backoff, leases."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
from sqlalchemy import select, text

from app.config import settings
from app.database import SessionLocal
from app.models import WebhookDelivery
from app.services import webhooks
from app.workers.webhook_tasks import claim_due, dispatch_due, record_outcome
from tests.helpers import API, count, funded_user, register, transfer


class Receiver:
    """A fake webhook receiver that records requests and answers with a chosen status code."""

    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code
        self.requests: list[httpx.Request] = []

    def client(self) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(self.status_code)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _deliveries() -> list[WebhookDelivery]:
    async with SessionLocal() as session:
        return list(await session.scalars(select(WebhookDelivery).order_by(WebhookDelivery.created_at)))


async def _make_all_due() -> None:
    async with SessionLocal() as session:
        await session.execute(text("UPDATE webhook_deliveries SET next_attempt_at = now() WHERE status = 'pending'"))
        await session.commit()


async def test_every_money_movement_writes_one_outbox_event(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    response = await transfer(client, alice, bob.wallet_id, '10.00')

    deposit_event, transfer_event = await _deliveries()
    assert deposit_event.event_type == 'deposit.completed'
    assert transfer_event.event_type == 'transfer.completed'
    assert transfer_event.status == 'pending'
    assert transfer_event.payload['id'] == str(transfer_event.id)
    assert transfer_event.payload['data'] == response.json()


async def test_a_refused_request_writes_no_event(client):
    alice = await register(client, 'Alice')
    bob = await register(client, 'Bob')
    assert (await transfer(client, alice, bob.wallet_id, '10.00')).status_code == 422
    assert await count('webhook_deliveries') == 0


async def test_delivery_is_signed_and_marked_delivered(client):
    await funded_user(client, 'Alice', '100.00')
    receiver = Receiver(200)

    async with receiver.client() as http:
        assert await dispatch_due(SessionLocal, http) == 1

    [request] = receiver.requests
    [delivery] = await _deliveries()
    body = request.content.decode()
    assert str(request.url) == settings.webhook_url
    assert request.headers[webhooks.EVENT_ID_HEADER] == str(delivery.id)
    assert webhooks.verify(settings.webhook_secret, request.headers[webhooks.SIGNATURE_HEADER], body)
    assert json.loads(body)['type'] == 'deposit.completed'
    assert delivery.status == 'delivered'
    assert delivery.attempts == 1
    assert delivery.delivered_at is not None


async def test_failed_delivery_is_retried_with_backoff(client):
    await funded_user(client, 'Alice', '100.00')
    receiver = Receiver(500)

    async with receiver.client() as http:
        await dispatch_due(SessionLocal, http)
        # Not due yet: the backoff pushed the next attempt into the future.
        assert await dispatch_due(SessionLocal, http) == 0

    [delivery] = await _deliveries()
    assert delivery.status == 'pending'
    assert delivery.attempts == 1
    assert delivery.last_error == 'HTTP 500'
    async with SessionLocal() as session:
        wait = await session.scalar(text('SELECT EXTRACT(EPOCH FROM next_attempt_at - now()) FROM webhook_deliveries'))
    assert 5 < wait <= 10  # first backoff step is 10 seconds


async def test_delivery_gives_up_after_max_attempts(client):
    await funded_user(client, 'Alice', '100.00')
    receiver = Receiver(503)

    async with receiver.client() as http:
        for _ in range(settings.webhook_max_attempts):
            await _make_all_due()
            await dispatch_due(SessionLocal, http)
        await _make_all_due()
        assert await dispatch_due(SessionLocal, http) == 0  # dead events are never picked up again

    [delivery] = await _deliveries()
    assert delivery.status == 'dead'
    assert delivery.attempts == settings.webhook_max_attempts
    assert len(receiver.requests) == settings.webhook_max_attempts


async def test_network_errors_are_retried(client):
    await funded_user(client, 'Alice', '100.00')

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('connection refused', request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
        await dispatch_due(SessionLocal, http)

    [delivery] = await _deliveries()
    assert delivery.status == 'pending'
    assert delivery.last_error.startswith('ConnectError')


async def test_a_crashed_worker_lease_expires_and_the_event_is_redelivered(client):
    await funded_user(client, 'Alice', '100.00')

    async with SessionLocal() as session:
        [claimed] = await claim_due(session, 10)
    # ...the worker crashes here, before recording any outcome.

    async with SessionLocal() as session:
        assert await claim_due(session, 10) == []  # still leased to the crashed worker
    await _make_all_due()  # fast-forward past the lease
    async with SessionLocal() as session:
        [reclaimed] = await claim_due(session, 10)
    assert reclaimed.id == claimed.id
    assert reclaimed.attempts == 2

    # The crashed worker's late result must not overwrite the newer attempt.
    async with SessionLocal() as session:
        await record_outcome(session, claimed, None)
    [delivery] = await _deliveries()
    assert delivery.status == 'pending'


async def test_parallel_workers_never_claim_the_same_event(client):
    alice = await funded_user(client, 'Alice', '1000.00')
    bob = await register(client, 'Bob')
    for _ in range(29):
        await transfer(client, alice, bob.wallet_id, '1.00')

    async def claim():
        async with SessionLocal() as session:
            return await claim_due(session, 10)

    batches = await asyncio.gather(*(claim() for _ in range(5)))
    claimed_ids = [delivery.id for batch in batches for delivery in batch]
    assert len(claimed_ids) == 30
    assert len(set(claimed_ids)) == 30


async def test_admin_can_retry_a_dead_event(client):
    await funded_user(client, 'Alice', '100.00')
    async with SessionLocal() as session:
        await session.execute(text("UPDATE webhook_deliveries SET status = 'dead', attempts = 6"))
        await session.commit()
    admin = {'X-Admin-Key': 'test-admin-key'}

    dead = await client.get(f'{API}/admin/webhooks', params={'status': 'dead'}, headers=admin)
    [event] = dead.json()
    retry = await client.post(f"{API}/admin/webhooks/{event['id']}/retry", headers=admin)
    assert retry.status_code == 202

    async with Receiver(200).client() as http:
        assert await dispatch_due(SessionLocal, http) == 1
    [delivery] = await _deliveries()
    assert delivery.status == 'delivered'


def test_signature_verification_rejects_tampering_and_old_events():
    secret, body = 'secret', '{"amount":"10.00"}'
    header = webhooks.sign(secret, body)

    assert webhooks.verify(secret, header, body)
    assert not webhooks.verify(secret, header, body.replace('10.00', '99.00'))  # modified body
    assert not webhooks.verify('wrong-secret', header, body)
    assert not webhooks.verify(secret, 'garbage', body)
    old = webhooks.sign(secret, body, timestamp=int(time.time()) - 3600)
    assert not webhooks.verify(secret, old, body)  # replayed an hour later
