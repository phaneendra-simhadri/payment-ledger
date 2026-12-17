from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import EmailStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.domain import Currency
from app.models import User
from app.schemas.account import AccountOut, CreateAccountRequest, HistoryPage, RecipientOut
from app.services import accounts
from app.services.rate_limiter import limit_mutations, limit_reads

router = APIRouter(tags=['accounts'])


@router.get('/accounts', response_model=list[AccountOut])
async def list_accounts(user: User = Depends(limit_reads), session: AsyncSession = Depends(get_session)) -> list[AccountOut]:
    return [accounts.account_out(wallet) for wallet in await accounts.list_wallets(session, user.id)]


@router.post('/accounts', status_code=201, response_model=AccountOut)
async def create_account(
    body: CreateAccountRequest, user: User = Depends(limit_mutations), session: AsyncSession = Depends(get_session)
) -> AccountOut:
    return accounts.account_out(await accounts.create_wallet(session, user.id, body.currency))


@router.get('/accounts/{account_id}', response_model=AccountOut)
async def get_account(
    account_id: UUID, user: User = Depends(limit_reads), session: AsyncSession = Depends(get_session)
) -> AccountOut:
    return accounts.account_out(await accounts.get_owned_wallet(session, user.id, account_id))


@router.get('/accounts/{account_id}/transactions', response_model=HistoryPage)
async def account_history(
    account_id: UUID,
    cursor: str | None = Query(None, max_length=200, description='next_cursor from the previous page'),
    limit: int = Query(20, ge=1, le=100),
    user: User = Depends(limit_reads),
    session: AsyncSession = Depends(get_session),
) -> HistoryPage:
    """The wallet's entries, newest first, with running balances. Page with `next_cursor`."""
    account = await accounts.get_owned_wallet(session, user.id, account_id)
    return await accounts.history(session, account, cursor, limit)


@router.get('/recipients', response_model=RecipientOut)
async def find_recipient(
    email: EmailStr, currency: Currency = 'INR', _: User = Depends(limit_reads), session: AsyncSession = Depends(get_session)
) -> RecipientOut:
    """Resolve an email to the wallet that should receive a transfer, so the sender can confirm the name."""
    return await accounts.find_recipient(session, email, currency)
