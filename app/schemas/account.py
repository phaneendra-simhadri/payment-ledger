from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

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
    currency: str
    counterparty: Counterparty
    description: str | None
    created_at: datetime


class HistoryPage(BaseModel):
    account_id: UUID
    items: list[HistoryItem]
    page: int
    page_size: int
    total: int
