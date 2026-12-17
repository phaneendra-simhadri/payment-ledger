from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models._time import utcnow


class LedgerEntry(Base):
    """One side of a transaction: money leaving (debit) or arriving at (credit) an account.

    Sign convention, used everywhere: balance = sum(credits) - sum(debits).

    The database enforces two rules no matter what the application does:
      * append-only: UPDATE and DELETE on this table raise an error;
      * balanced: at COMMIT, every transaction's credits must equal its debits.

    `seq` is assigned by the database on insert and only ever grows. A wallet's entries are
    inserted while the wallet row is locked, so `seq` order is the exact order in which its
    balance changed. `balance_after` is the wallet balance right after this entry (a bank
    statement's running balance); it is NULL for system accounts, which are never locked.
    """

    __tablename__ = 'ledger_entries'

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('transactions.id'))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('accounts.id'))
    direction: Mapped[str] = mapped_column(String(6))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), unique=True)
    balance_after: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
