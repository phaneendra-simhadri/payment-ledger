from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.domain import Currency, Direction, TransactionType
from app.schemas.common import RequestModel


class CreateAccountRequest(RequestModel):
    currency: Currency


class AccountOut(BaseModel):
    account_id: UUID
    currency: str
    balance: str
    created_at: datetime


class RecipientOut(BaseModel):
    """What a sender sees before paying someone: enough to confirm it is the right person."""

    account_id: UUID
    name: str
    currency: str


class Counterparty(BaseModel):
    account_id: UUID
    name: str


class HistoryItem(BaseModel):
    transaction_id: UUID
    type: TransactionType
    direction: Direction
    amount: str
    # The wallet balance right after this entry, like the running balance on a bank statement.
    balance_after: str | None
    currency: str
    # Withdrawals carry their payout's status; everything else is final when it is written.
    status: Literal['completed', 'pending', 'settled', 'failed']
    payout_id: UUID | None
    counterparty: Counterparty
    description: str | None
    created_at: datetime


class HistoryPage(BaseModel):
    account_id: UUID
    items: list[HistoryItem]
    next_cursor: str | None = Field(description='Pass as ?cursor= to get the next (older) page. null on the last page.')
