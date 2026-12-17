from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models._time import utcnow


class Account(Base):
    """A wallet owned by a user, or a system account owned by the platform.

    `balance` is a cache of the ledger, kept for user wallets only:
      * it is updated in the same database transaction that writes the ledger entries,
        while the wallet row is locked, so it can never disagree with a committed ledger;
      * a CHECK constraint makes a negative wallet balance impossible at the database level;
      * the reconciliation job independently recomputes it from `ledger_entries`.
    System accounts are touched by almost every deposit and withdrawal. Updating a balance
    column on them would make every such request wait on one row, so their balance is always
    derived from the ledger instead and the column stays at 0.
    """

    __tablename__ = 'accounts'

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id'))
    account_type: Mapped[str] = mapped_column(String(20))
    currency: Mapped[str] = mapped_column(String(3))
    balance: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal('0.00'))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
