from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models import User
from app.routers._money import MONEY_RESPONSES, respond
from app.schemas.transaction import TransactionOut, WithdrawalOut, WithdrawalRequest
from app.services import ledger
from app.services.idempotency import idempotency_key_header
from app.services.rate_limiter import limit_mutations

router = APIRouter(prefix='/withdrawals', tags=['money'])


@router.post('', status_code=201, response_model=WithdrawalOut, responses=MONEY_RESPONSES)
async def create_withdrawal(
    body: WithdrawalRequest,
    response: Response,
    user: User = Depends(limit_mutations),
    key: str = Depends(idempotency_key_header),
    session: AsyncSession = Depends(get_session),
) -> TransactionOut:
    """Send money from your wallet to your bank account.

    The money leaves the wallet at once and the payout starts as `pending`. It becomes
    `settled` when the bank confirms, or `failed` (and the money returns to the wallet) if the
    bank rejects it. Follow it with GET /payouts/{payout_id} or the `withdrawal.*` webhooks.
    """
    return respond(response, await ledger.withdraw(session, user, key, body))
