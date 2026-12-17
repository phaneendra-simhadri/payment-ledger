"""A stand-in for the bank, so payouts settle in development and demos.

In production this module would not exist. The bank reports each payout's outcome (a
settlement file, or a signed callback), and that report calls `payouts.resolve` exactly as
this simulator does.

Rules, like the magic test card numbers of a payment provider's test mode:
  * a payout is answered `payout_settlement_delay_seconds` after it was made;
  * an amount ending in .13 (for example 250.13) is returned by the bank, so the failure path
    can be tried from the UI; every other payout settles.

Several workers can run this at once. Two of them may pick the same payout, but `resolve`
locks the payout row, so the second call waits, sees it already resolved, and does nothing.
The bank's decision depends only on the amount, so both workers always ask for the same outcome.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.errors import ApiError
from app.models import Payout
from app.services import payouts

logger = structlog.get_logger(__name__)

RETURNED_CENTS = Decimal('0.13')
RETURN_REASON = 'Returned by the bank: the beneficiary account could not be credited (simulated)'


def bank_decision(amount: Decimal) -> tuple[payouts.Outcome, str | None]:
    if amount % 1 == RETURNED_CENTS:
        return 'failed', RETURN_REASON
    return 'settled', None


async def answer_due_payouts(session_factory: async_sessionmaker[AsyncSession], limit: int = 50) -> int:
    """Resolve pending payouts older than the settlement delay. Returns how many were resolved."""
    async with session_factory() as session:
        due = (
            await session.execute(
                select(Payout.id, Payout.amount)
                .where(
                    Payout.status == 'pending',
                    Payout.created_at <= func.now() - timedelta(seconds=settings.payout_settlement_delay_seconds),
                )
                .order_by(Payout.created_at)
                .limit(limit)
            )
        ).all()

    resolved = 0
    for payout_id, amount in due:
        outcome, reason = bank_decision(amount)
        async with session_factory() as session:
            try:
                result = await payouts.resolve(session, payout_id, outcome, reason)
            except ApiError as exc:  # resolved by an operator in the meantime
                logger.info('payout_already_resolved', payout_id=str(payout_id), error=exc.code)
                continue
        if result.changed:
            resolved += 1
            logger.info('payout_resolved', payout_id=str(payout_id), status=outcome)
    return resolved
