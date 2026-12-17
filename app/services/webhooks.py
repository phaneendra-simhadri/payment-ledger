"""Webhook events: recording them in the outbox, and signing them.

Signature scheme (the same idea Stripe uses):

    X-Ledger-Signature: t=<unix timestamp>,v1=<hex HMAC-SHA256(secret, "<timestamp>.<raw body>")>

The receiver recomputes the HMAC over the raw body. A match proves the event came from us and
was not modified. Putting the timestamp inside the signed data lets the receiver reject old
captured events that someone replays later.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import WebhookDelivery

SIGNATURE_HEADER = 'X-Ledger-Signature'
EVENT_ID_HEADER = 'X-Ledger-Event-Id'
DEFAULT_TOLERANCE_SECONDS = 300


def enqueue_event(session: AsyncSession, *, transaction_id: uuid.UUID, event_type: str, data: dict[str, Any]) -> None:
    """Add an event to the outbox. The caller's commit makes it durable together with the money movement."""
    if not settings.webhook_url:
        return
    event_id = uuid.uuid4()
    session.add(
        WebhookDelivery(
            id=event_id,
            transaction_id=transaction_id,
            event_type=event_type,
            target_url=settings.webhook_url,
            payload={'id': str(event_id), 'type': event_type, 'data': data},
        )
    )


def serialize(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(',', ':'))


def _hmac(secret: str, timestamp: int, body: str) -> str:
    return hmac.new(secret.encode(), f'{timestamp}.{body}'.encode(), hashlib.sha256).hexdigest()


def sign(secret: str, body: str, timestamp: int | None = None) -> str:
    timestamp = int(time.time()) if timestamp is None else timestamp
    return f't={timestamp},v1={_hmac(secret, timestamp, body)}'


def verify(secret: str, header: str, body: str, tolerance: int = DEFAULT_TOLERANCE_SECONDS, now: float | None = None) -> bool:
    """What a receiver runs. Constant-time comparison, so timing reveals nothing about the expected value."""
    try:
        parts = dict(item.split('=', 1) for item in header.split(','))
        timestamp = int(parts['t'])
        signature = parts['v1']
    except (KeyError, ValueError):
        return False
    now = time.time() if now is None else now
    if abs(now - timestamp) > tolerance:
        return False
    return hmac.compare_digest(signature, _hmac(secret, timestamp, body))
