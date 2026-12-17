"""Payouts: what happens after a withdrawal, when the bank answers.

A withdrawal (services/ledger.py) moves money wallet -> payout_clearing and opens a payout in
state `pending`. Later the bank, or an operator acting on the bank's report, resolves it:

    settle:  payout_clearing -> system_bank    status pending -> settled
    fail:    payout_clearing -> wallet         status pending -> failed   (the user gets the money back)

`resolve` is safe to call any number of times, from any number of workers at once:

  * The payout row is locked (SELECT ... FOR UPDATE) before its status is read, so two
    resolutions of the same payout run one after the other, never interleaved.
  * Asking for the state it is already in is a no-op that returns the payout ("settle" twice
    is fine). Asking for the other state is refused with 409: a settled payout cannot fail.
  * The closing transaction uses a deterministic idempotency key, `sys/payout/<id>/settle`
    or `.../reverse`, so even a bug that skipped the state check could not post it twice.
    User keys cannot contain "/", so no client can take one of these keys first.

Lock order: the payout row first, then (on failure) the wallet. A withdrawal locks the wallet
and inserts a NEW payout row, and never locks an existing payout, so no cycle is possible.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import PAYOUT_CLEARING, SYSTEM_BANK
from app.errors import ApiError
from app.models import Payout, Transaction
from app.models._time import utcnow
from app.schemas.transaction import PayoutOut
from app.services.idempotency import request_fingerprint
from app.services.ledger import lock_accounts, payout_out, set_lock_timeout, system_account_id, write_entries
from app.services.metrics import PAYOUTS_RESOLVED
from app.services.webhooks import enqueue_event

Outcome = Literal['settled', 'failed']


@dataclass(frozen=True)
class Resolution:
    payout: PayoutOut
    changed: bool  # False when the payout was already in the requested state


async def resolve(session: AsyncSession, payout_id: UUID, outcome: Outcome, reason: str | None = None) -> Resolution:
    if outcome == 'failed' and not reason:
        raise ValueError('a failed payout needs a reason')

    await set_lock_timeout(session)
    payout = await session.scalar(
        select(Payout).where(Payout.id == payout_id).with_for_update().execution_options(populate_existing=True)
    )
    if payout is None:
        raise ApiError(404, 'PAYOUT_NOT_FOUND', 'Payout not found')
    if payout.status == outcome:
        result = payout_out(payout)
        await session.rollback()
        return Resolution(result, changed=False)
    if payout.status != 'pending':
        raise ApiError(409, 'PAYOUT_ALREADY_RESOLVED', f'This payout is already {payout.status}')

    clearing_id = await system_account_id(session, PAYOUT_CLEARING, payout.currency)
    if outcome == 'settled':
        tx_type, action = 'payout_settlement', 'settle'
        counterparty_id = await system_account_id(session, SYSTEM_BANK, payout.currency)
    else:
        tx_type, action = 'payout_reversal', 'reverse'
        counterparty_id = payout.account_id  # the wallet: locked below, it gets the money back
    accounts = await lock_accounts(session, [clearing_id, counterparty_id])

    transaction = Transaction(
        initiated_by=payout.user_id,  # on behalf of the user who asked for the withdrawal
        idempotency_key=f'sys/payout/{payout.id}/{action}',
        request_hash=request_fingerprint(tx_type, {'payout_id': str(payout.id)}),
        type=tx_type, amount=payout.amount, currency=payout.currency,
        description=reason if outcome == 'failed' else None,
    )
    session.add(transaction)
    await session.flush()
    write_entries(session, transaction, debit=accounts[clearing_id], credit=accounts[counterparty_id])

    payout.status = outcome
    payout.resolution_transaction_id = transaction.id
    payout.resolved_at = utcnow()
    payout.failure_reason = reason if outcome == 'failed' else None
    result = payout_out(payout)
    enqueue_event(
        session, transaction_id=transaction.id, event_type=f'withdrawal.{outcome}', data=result.model_dump(mode='json')
    )
    await session.commit()
    PAYOUTS_RESOLVED.labels(outcome).inc()
    return Resolution(result, changed=True)


async def list_for_user(session: AsyncSession, user_id: UUID, status: str | None, limit: int) -> list[PayoutOut]:
    query = select(Payout).where(Payout.user_id == user_id)
    if status is not None:
        query = query.where(Payout.status == status)
    rows = await session.scalars(query.order_by(Payout.created_at.desc(), Payout.id.desc()).limit(limit))
    return [payout_out(payout) for payout in rows]


async def get_for_user(session: AsyncSession, user_id: UUID, payout_id: UUID) -> PayoutOut:
    payout = await session.get(Payout, payout_id)
    if payout is None or payout.user_id != user_id:
        raise ApiError(404, 'PAYOUT_NOT_FOUND', 'Payout not found')
    return payout_out(payout)
