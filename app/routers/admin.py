"""Operator endpoints, protected by the X-Admin-Key header (disabled when ADMIN_API_KEY is unset)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.domain import PayoutStatus
from app.errors import ApiError
from app.jobs.reconciliation import ReconciliationAlreadyRunning, run_reconciliation
from app.models import Payout, ReconciliationLog, WebhookDelivery
from app.schemas.transaction import FailPayoutRequest, PayoutOut
from app.security import require_admin
from app.services import payouts
from app.services.ledger import payout_out

router = APIRouter(prefix='/admin', tags=['admin'], dependencies=[Depends(require_admin)])


class ReconciliationOut(BaseModel):
    id: UUID
    run_at: datetime
    status: str
    accounts_checked: int
    transactions_checked: int
    mismatches_found: int
    details: dict[str, Any]
    duration_ms: int


class WebhookOut(BaseModel):
    id: UUID
    transaction_id: UUID
    event_type: str
    status: str
    attempts: int
    next_attempt_at: datetime
    last_error: str | None
    delivered_at: datetime | None
    created_at: datetime


def reconciliation_out(log: ReconciliationLog) -> ReconciliationOut:
    return ReconciliationOut(**{field: getattr(log, field) for field in ReconciliationOut.model_fields})


@router.post('/reconciliations', response_model=ReconciliationOut)
async def reconcile_now(session: AsyncSession = Depends(get_session)) -> ReconciliationOut:
    try:
        return reconciliation_out(await run_reconciliation(session))
    except ReconciliationAlreadyRunning:
        raise ApiError(409, 'RECONCILIATION_RUNNING', 'A reconciliation run is already in progress') from None


@router.get('/reconciliations/latest', response_model=ReconciliationOut)
async def latest_reconciliation(session: AsyncSession = Depends(get_session)) -> ReconciliationOut:
    log = await session.scalar(select(ReconciliationLog).order_by(ReconciliationLog.run_at.desc()).limit(1))
    if log is None:
        raise ApiError(404, 'NOT_FOUND', 'Reconciliation has not run yet')
    return reconciliation_out(log)


@router.get('/webhooks', response_model=list[WebhookOut])
async def list_webhooks(
    status: Literal['pending', 'delivered', 'dead'] = 'dead',
    limit: int = Query(50, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[WebhookOut]:
    rows = await session.scalars(
        select(WebhookDelivery)
        .where(WebhookDelivery.status == status)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(limit)
    )
    return [WebhookOut(**{field: getattr(row, field) for field in WebhookOut.model_fields}) for row in rows]


@router.post('/webhooks/{event_id}/retry', status_code=202)
async def retry_webhook(event_id: UUID, session: AsyncSession = Depends(get_session)) -> dict[str, str]:
    """Send a dead event again, for example after the receiver has been fixed."""
    result = await session.execute(
        update(WebhookDelivery)
        .where(WebhookDelivery.id == event_id, WebhookDelivery.status == 'dead')
        .values(status='pending', attempts=0, next_attempt_at=func.now(), last_error=None)
    )
    await session.commit()
    if result.rowcount == 0:
        raise ApiError(404, 'NOT_FOUND', 'No dead webhook event with that id')
    return {'status': 'scheduled'}


# --- Payouts: what an operator does with the bank's report -------------------------------------


@router.get('/payouts', response_model=list[PayoutOut])
async def list_payouts(
    status: PayoutStatus = 'pending',
    limit: int = Query(50, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[PayoutOut]:
    """Payouts in one state, oldest first: the order in which the bank should answer them."""
    rows = await session.scalars(
        select(Payout).where(Payout.status == status).order_by(Payout.created_at, Payout.id).limit(limit)
    )
    return [payout_out(payout) for payout in rows]


@router.post('/payouts/{payout_id}/settle', response_model=PayoutOut)
async def settle_payout(payout_id: UUID, session: AsyncSession = Depends(get_session)) -> PayoutOut:
    """The bank confirmed the payout. Safe to repeat; refused (409) if the payout already failed."""
    return (await payouts.resolve(session, payout_id, 'settled')).payout


@router.post('/payouts/{payout_id}/fail', response_model=PayoutOut)
async def fail_payout(
    payout_id: UUID, body: FailPayoutRequest, session: AsyncSession = Depends(get_session)
) -> PayoutOut:
    """The bank returned the payout: the money goes back to the wallet. Refused (409) if it already settled."""
    return (await payouts.resolve(session, payout_id, 'failed', body.reason)).payout
