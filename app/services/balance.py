"""Balances computed from the ledger itself, the source of truth.

The API reads the cached `accounts.balance` (one row, O(1)). This module recomputes a balance
from the entries (O(number of entries)). Reconciliation and tests use it to prove the cache is
right.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LedgerEntry

# balance = sum(credits) - sum(debits)
SIGNED_AMOUNT = case((LedgerEntry.direction == 'credit', LedgerEntry.amount), else_=-LedgerEntry.amount)


async def ledger_balance(session: AsyncSession, account_id: UUID) -> Decimal:
    total = await session.scalar(
        select(func.coalesce(func.sum(SIGNED_AMOUNT), 0)).where(LedgerEntry.account_id == account_id)
    )
    return Decimal(total)
