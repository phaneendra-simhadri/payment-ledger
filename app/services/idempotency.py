"""Idempotency keys: a retried request must never move money twice.

The client generates a unique key per logical operation (for example when the user presses
"Send") and sends it in the `Idempotency-Key` header. It sends the same key again if it
retries after a timeout or a dropped connection. The server stores the key on the transaction
it created, under a UNIQUE (user, key) constraint, so:

  * same key, same request      -> the original transaction is returned (a "replay"), no new money moves
  * same key, different request -> 409 IDEMPOTENCY_KEY_REUSED, because that is a client bug
  * different user, same key    -> unrelated; keys are scoped per user

Keys are kept for as long as the transaction exists. There is no expiry window in which a
late retry could slip through.

Requests that fail validation (for example insufficient funds) move no money and store
nothing, so retrying them with the same key is safe and simply re-evaluates the request.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from uuid import UUID

from fastapi import Header
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ApiError
from app.models import Transaction

_KEY_RE = re.compile(r'[A-Za-z0-9_.:-]{1,64}')


async def idempotency_key_header(idempotency_key: str | None = Header(default=None)) -> str:
    """FastAPI dependency that reads and validates the Idempotency-Key header."""
    if idempotency_key is None:
        raise ApiError(400, 'IDEMPOTENCY_KEY_REQUIRED', 'The Idempotency-Key header is required for this request')
    if not _KEY_RE.fullmatch(idempotency_key):
        raise ApiError(400, 'IDEMPOTENCY_KEY_INVALID', 'Idempotency-Key must be 1-64 characters of [A-Za-z0-9_.:-]')
    return idempotency_key


def request_fingerprint(operation: str, payload: dict[str, Any]) -> str:
    """A stable hash of what the client asked for, used to detect a key reused for a different request."""
    canonical = json.dumps({'operation': operation, 'payload': payload}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


async def find_previous(session: AsyncSession, user_id: UUID, key: str, fingerprint: str) -> Transaction | None:
    """The transaction this key already produced, or None if the key is new.

    Raises 409 if the key was used before for a different request.
    """
    previous = await session.scalar(
        select(Transaction).where(Transaction.initiated_by == user_id, Transaction.idempotency_key == key)
    )
    if previous is not None and previous.request_hash != fingerprint:
        raise ApiError(
            409, 'IDEMPOTENCY_KEY_REUSED',
            'This Idempotency-Key was already used for a different request. Use a new key for a new operation.',
        )
    return previous
