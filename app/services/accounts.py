"""Wallets: creating them, reading them, their history, and finding a recipient."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.domain import USER_WALLET, format_money
from app.errors import ApiError
from app.models import Account, LedgerEntry, Transaction, User
from app.schemas.account import AccountOut, Counterparty, HistoryItem, HistoryPage, RecipientOut

BANK_COUNTERPARTY_NAME = 'Bank account'


def account_out(account: Account) -> AccountOut:
    return AccountOut(
        account_id=account.id,
        currency=account.currency,
        balance=format_money(account.balance),
        created_at=account.created_at,
    )


async def create_wallet(session: AsyncSession, user_id: UUID, currency: str) -> Account:
    wallet = Account(owner_id=user_id, account_type=USER_WALLET, currency=currency)
    session.add(wallet)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise ApiError(409, 'ACCOUNT_EXISTS', f'You already have a {currency} wallet') from None
    return wallet


async def list_wallets(session: AsyncSession, user_id: UUID) -> list[Account]:
    result = await session.scalars(
        select(Account)
        .where(Account.owner_id == user_id, Account.account_type == USER_WALLET)
        .order_by(Account.created_at)
    )
    return list(result)


async def get_owned_wallet(session: AsyncSession, user_id: UUID, account_id: UUID) -> Account:
    account = await session.get(Account, account_id)
    if account is None or account.owner_id != user_id:
        raise ApiError(404, 'ACCOUNT_NOT_FOUND', 'Account not found')
    return account


async def find_recipient(session: AsyncSession, email: str, currency: str) -> RecipientOut:
    row = (
        await session.execute(
            select(Account.id, User.name, Account.currency)
            .join(User, User.id == Account.owner_id)
            .where(User.email == email.lower(), Account.currency == currency, Account.is_active.is_(True))
        )
    ).first()
    if row is None:
        raise ApiError(404, 'RECIPIENT_NOT_FOUND', f'No {currency} wallet found for that email')
    return RecipientOut(account_id=row.id, name=row.name, currency=row.currency)


async def history(session: AsyncSession, account: Account, page: int, page_size: int) -> HistoryPage:
    """The account's ledger entries, newest first, each with the account on the other side."""
    mine = aliased(LedgerEntry)
    other = aliased(LedgerEntry)
    other_account = aliased(Account)
    rows = await session.execute(
        select(
            mine.transaction_id, mine.direction, mine.amount, mine.created_at,
            Transaction.type, Transaction.currency, Transaction.description,
            other.account_id.label('counterparty_id'), User.name.label('counterparty_name'),
        )
        .join(Transaction, Transaction.id == mine.transaction_id)
        .join(other, and_(other.transaction_id == mine.transaction_id, other.id != mine.id))
        .join(other_account, other_account.id == other.account_id)
        .outerjoin(User, User.id == other_account.owner_id)
        .where(mine.account_id == account.id)
        .order_by(mine.created_at.desc(), mine.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    total = await session.scalar(select(func.count()).select_from(LedgerEntry).where(LedgerEntry.account_id == account.id))
    items = [
        HistoryItem(
            transaction_id=row.transaction_id,
            type=row.type,
            direction=row.direction,
            amount=format_money(row.amount),
            currency=row.currency,
            counterparty=Counterparty(account_id=row.counterparty_id, name=row.counterparty_name or BANK_COUNTERPARTY_NAME),
            description=row.description,
            created_at=row.created_at,
        )
        for row in rows
    ]
    return HistoryPage(account_id=account.id, items=items, page=page, page_size=page_size, total=total or 0)
