"""Delivering webhook events from the outbox.

    claim  ->  POST to the receiver  ->  record the outcome

Claim: one UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED) RETURNING picks due
rows, bumps `attempts` and moves `next_attempt_at` into the future (the lease). SKIP LOCKED
lets several workers claim in parallel without ever getting the same row.

Deliver: the HTTP call happens outside any database transaction, so a slow receiver never
holds a database connection or a lock.

Record: success marks the row delivered; failure schedules a retry with exponential backoff,
or marks it dead after `webhook_max_attempts`. The update only applies if `attempts` still
matches what we claimed. If our lease expired and another worker re-claimed the row, our late
result is discarded instead of overwriting theirs.

If a worker crashes between claim and record, the lease runs out and the row is claimed again.
Events can therefore arrive more than once (at-least-once delivery), and the receiver dedupes
them by event id.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.models import WebhookDelivery
from app.services.metrics import WEBHOOK_ATTEMPTS
from app.services.webhooks import EVENT_ID_HEADER, SIGNATURE_HEADER, serialize, sign

logger = structlog.get_logger(__name__)

LEASE = timedelta(seconds=60)  # must be longer than the HTTP timeout


def backoff(attempt: int) -> timedelta:
    """Delay before the next try: 10s, 40s, 160s, 640s, ... capped at one hour."""
    return timedelta(seconds=min(10 * 4 ** (attempt - 1), 3600))


@dataclass(frozen=True)
class ClaimedDelivery:
    id: UUID
    target_url: str
    payload: dict[str, Any]
    attempts: int


async def claim_due(session: AsyncSession, limit: int) -> list[ClaimedDelivery]:
    due = (
        select(WebhookDelivery.id)
        .where(WebhookDelivery.status == 'pending', WebhookDelivery.next_attempt_at <= func.now())
        .order_by(WebhookDelivery.next_attempt_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    rows = await session.execute(
        update(WebhookDelivery)
        .where(WebhookDelivery.id.in_(due))
        .values(attempts=WebhookDelivery.attempts + 1, next_attempt_at=func.now() + LEASE)
        .returning(WebhookDelivery.id, WebhookDelivery.target_url, WebhookDelivery.payload, WebhookDelivery.attempts)
    )
    claimed = [ClaimedDelivery(*row) for row in rows]
    await session.commit()
    return claimed


async def deliver(client: httpx.AsyncClient, delivery: ClaimedDelivery) -> str | None:
    """POST the event. Returns None on success, otherwise a short description of the failure."""
    body = serialize(delivery.payload)
    try:
        response = await client.post(
            delivery.target_url,
            content=body,
            headers={
                'Content-Type': 'application/json',
                SIGNATURE_HEADER: sign(settings.webhook_secret, body),
                EVENT_ID_HEADER: str(delivery.id),
            },
            timeout=settings.webhook_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        return f'{type(exc).__name__}: {exc}'[:500]
    if 200 <= response.status_code < 300:
        return None
    return f'HTTP {response.status_code}'


async def record_outcome(session: AsyncSession, delivery: ClaimedDelivery, error: str | None) -> str:
    if error is None:
        outcome, values = 'delivered', {'status': 'delivered', 'delivered_at': func.now(), 'last_error': None}
    elif delivery.attempts >= settings.webhook_max_attempts:
        outcome, values = 'dead', {'status': 'dead', 'last_error': error}
    else:
        outcome, values = 'retry', {'next_attempt_at': func.now() + backoff(delivery.attempts), 'last_error': error}

    await session.execute(
        update(WebhookDelivery)
        .where(WebhookDelivery.id == delivery.id, WebhookDelivery.attempts == delivery.attempts)
        .values(**values)
    )
    await session.commit()
    WEBHOOK_ATTEMPTS.labels(outcome).inc()
    log = logger.warning if outcome == 'dead' else logger.info
    log('webhook_attempt', event_id=str(delivery.id), attempt=delivery.attempts, outcome=outcome, error=error)
    return outcome


async def dispatch_due(session_factory: async_sessionmaker[AsyncSession], client: httpx.AsyncClient, batch_size: int = 20) -> int:
    """Claim a batch of due events and deliver them concurrently. Returns how many were claimed."""
    async with session_factory() as session:
        claimed = await claim_due(session, batch_size)

    async def handle(delivery: ClaimedDelivery) -> None:
        error = await deliver(client, delivery)
        async with session_factory() as session:
            await record_outcome(session, delivery, error)

    await asyncio.gather(*(handle(delivery) for delivery in claimed))
    return len(claimed)
