"""Wallets: creating them, reading them, their history, and finding a recipient."""

from __future__ import annotations

import base64
import binascii
import json
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.domain import USER_WALLET, format_money
from app.errors import ApiError
from app.models import Account, LedgerEntry, Payout, Transaction, User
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


def encode_cursor(seq: int) -> str:
    """Cursors are opaque to clients: they pass back what they were given and never build one."""
    return base64.urlsafe_b64encode(json.dumps({'seq': seq}).encode()).decode().rstrip('=')


def decode_cursor(cursor: str) -> int:
    try:
        seq = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))['seq']
    except (binascii.Error, ValueError, KeyError, TypeError):
        seq = None
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise ApiError(400, 'INVALID_CURSOR', 'The cursor is not valid. Use the next_cursor from a previous page.')
    return seq


async def history(session: AsyncSession, account: Account, cursor: str | None, limit: int) -> HistoryPage:
    """The account's ledger entries, newest first, each with the account on the other side.

    Keyset ("cursor") pagination on `seq`: each page asks for entries older than the last one
    it saw. Unlike OFFSET, it costs the same on page 1 and page 10,000 (one index range scan
    on (account_id, seq)), and an entry arriving while the user scrolls cannot shift the pages
    so that an item is shown twice or skipped.
    """
    mine = aliased(LedgerEntry)
    other = aliased(LedgerEntry)
    other_account = aliased(Account)
    query = (
        select(
            mine.seq, mine.transaction_id, mine.direction, mine.amount, mine.balance_after, mine.created_at,
            Transaction.type, Transaction.currency, Transaction.description,
            Payout.id.label('payout_id'), Payout.status.label('payout_status'),
            other.account_id.label('counterparty_id'), User.name.label('counterparty_name'),
        )
        .join(Transaction, Transaction.id == mine.transaction_id)
        .join(other, and_(other.transaction_id == mine.transaction_id, other.id != mine.id))
        .join(other_account, other_account.id == other.account_id)
        .outerjoin(User, User.id == other_account.owner_id)
        .outerjoin(Payout, Payout.withdrawal_transaction_id == mine.transaction_id)
        .where(mine.account_id == account.id)
    )
    if cursor is not None:
        query = query.where(mine.seq < decode_cursor(cursor))
    rows = list(await session.execute(query.order_by(mine.seq.desc()).limit(limit + 1)))

    has_more = len(rows) > limit  # fetched one extra row to learn whether another page exists
    rows = rows[:limit]
    items = [
        HistoryItem(
            transaction_id=row.transaction_id,
            type=row.type,
            direction=row.direction,
            amount=format_money(row.amount),
            balance_after=format_money(row.balance_after) if row.balance_after is not None else None,
            currency=row.currency,
            status=row.payout_status or 'completed',
            payout_id=row.payout_id,
            counterparty=Counterparty(account_id=row.counterparty_id, name=row.counterparty_name or BANK_COUNTERPARTY_NAME),
            description=row.description,
            created_at=row.created_at,
        )
        for row in rows
    ]
    return HistoryPage(
        account_id=account.id, items=items, next_cursor=encode_cursor(rows[-1].seq) if has_more else None
    )
