from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models._time import utcnow


class WebhookDelivery(Base):
    """An outgoing webhook event: the transactional outbox.

    The row is inserted in the same database transaction as the money movement, so an event
    exists if and only if the movement committed. The worker delivers it afterwards and
    retries with backoff. Delivery is at-least-once: receivers dedupe on the event id.

    `next_attempt_at` is both the retry schedule and the lease. When a worker claims a row it
    pushes `next_attempt_at` a little into the future. If that worker dies mid-delivery, the
    row simply becomes due again and another worker picks it up.
    """

    __tablename__ = 'webhook_deliveries'

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('transactions.id'))
    event_type: Mapped[str] = mapped_column(String(50))
    target_url: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20), default='pending')
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    last_error: Mapped[str | None] = mapped_column(Text)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
