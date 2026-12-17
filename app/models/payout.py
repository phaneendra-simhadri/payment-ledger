from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models._time import utcnow


class Payout(Base):
    """Money on its way from a wallet to the user's bank account.

        pending --settle--> settled    (clearing -> system bank: the money really left)
           \\----fail-----> failed     (clearing -> wallet: the bank returned it)

    The ledger records every step as a new transaction. This row only tracks where the
    payout is in that lifecycle, and CHECK constraints keep it consistent with the ledger:
    a pending payout has no closing transaction, a resolved one always has one.
    """

    __tablename__ = 'payouts'

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id'))
    account_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('accounts.id'))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(10), default='pending')
    withdrawal_transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('transactions.id'))
    resolution_transaction_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('transactions.id'))
    failure_reason: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
