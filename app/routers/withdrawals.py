from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models import User
from app.routers._money import MONEY_RESPONSES, respond
from app.schemas.transaction import TransactionOut, WithdrawalRequest
from app.services import ledger
from app.services.idempotency import idempotency_key_header
from app.services.rate_limiter import limit_mutations

router = APIRouter(prefix='/withdrawals', tags=['money'])


@router.post('', status_code=201, response_model=TransactionOut, responses=MONEY_RESPONSES)
async def create_withdrawal(
    body: WithdrawalRequest,
    response: Response,
    user: User = Depends(limit_mutations),
    key: str = Depends(idempotency_key_header),
    session: AsyncSession = Depends(get_session),
) -> TransactionOut:
    """Move money from your wallet out to your bank account."""
    return respond(response, await ledger.withdraw(session, user, key, body))
