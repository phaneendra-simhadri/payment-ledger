from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.domain import Currency, Direction, TransactionType
from app.schemas.common import Amount, RequestModel


class DepositRequest(RequestModel):
    account_id: UUID
    amount: Amount
    currency: Currency


class WithdrawalRequest(RequestModel):
    account_id: UUID
    amount: Amount
    currency: Currency


class TransferRequest(RequestModel):
    from_account_id: UUID
    to_account_id: UUID
    amount: Amount
    currency: Currency
    description: str | None = Field(default=None, max_length=140)


class EntryOut(BaseModel):
    account_id: UUID
    direction: Direction
    amount: str


class TransactionOut(BaseModel):
    transaction_id: UUID
    type: TransactionType
    amount: str
    currency: str
    description: str | None
    entries: list[EntryOut]
    created_at: datetime
