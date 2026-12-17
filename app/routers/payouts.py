from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.domain import PayoutStatus
from app.models import User
from app.schemas.transaction import PayoutOut
from app.services import payouts
from app.services.rate_limiter import limit_reads

router = APIRouter(prefix='/payouts', tags=['money'])


@router.get('', response_model=list[PayoutOut])
async def list_payouts(
    status: PayoutStatus | None = None,
    limit: int = Query(20, ge=1, le=100),
    user: User = Depends(limit_reads),
    session: AsyncSession = Depends(get_session),
) -> list[PayoutOut]:
    """Your payouts, newest first. `?status=pending` shows the money still on its way."""
    return await payouts.list_for_user(session, user.id, status, limit)


@router.get('/{payout_id}', response_model=PayoutOut)
async def get_payout(
    payout_id: UUID, user: User = Depends(limit_reads), session: AsyncSession = Depends(get_session)
) -> PayoutOut:
    return await payouts.get_for_user(session, user.id, payout_id)
