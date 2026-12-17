"""Reconciliation: independently audit the ledger.

The database constraints should make every check below impossible to fail. Reconciliation is
the independent auditor that proves it, and it catches anything the constraints cannot see,
such as someone editing a cached balance by hand. Checks:

  1. unbalanced transactions   - credits != debits, or fewer than two entries
  2. balance drift             - a wallet's cached balance != the sum of its ledger entries
  3. negative wallets          - a wallet whose ledger balance is below zero (same query as 2)
  4. global conservation       - the sum of every entry in the ledger must be exactly 0:
                                 money is only ever moved, never created or destroyed

All checks run in one REPEATABLE READ transaction, so they see one consistent snapshot even
while transfers keep committing. A transaction-scoped advisory lock ensures that only one run
happens at a time, even with several workers.
"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Account, ReconciliationLog, Transaction
from app.services.metrics import RECONCILIATION_MISMATCHES

logger = structlog.get_logger(__name__)

ADVISORY_LOCK_ID = 7_041_001  # any constant shared by all workers
MAX_REPORTED = 100  # cap the size of each list stored in the report

UNBALANCED_TRANSACTIONS = text("""
    SELECT t.id::text AS transaction_id,
           COUNT(e.id) AS entries,
           COALESCE(SUM(CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END), 0) AS net
      FROM transactions t
      LEFT JOIN ledger_entries e ON e.transaction_id = t.id
     GROUP BY t.id
    HAVING COUNT(e.id) < 2
        OR COALESCE(SUM(CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END), 0) <> 0
     LIMIT :limit
""")

WALLET_DRIFT = text("""
    SELECT a.id::text AS account_id, a.balance AS cached,
           COALESCE(SUM(CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END), 0) AS ledger
      FROM accounts a
      LEFT JOIN ledger_entries e ON e.account_id = a.id
     WHERE a.account_type = 'user_wallet'
     GROUP BY a.id
    HAVING a.balance <> COALESCE(SUM(CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END), 0)
        OR COALESCE(SUM(CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END), 0) < 0
     LIMIT :limit
""")

GLOBAL_NET = text("""
    SELECT COALESCE(SUM(CASE WHEN direction = 'credit' THEN amount ELSE -amount END), 0) FROM ledger_entries
""")


class ReconciliationAlreadyRunning(Exception):
    pass


async def run_reconciliation(session: AsyncSession) -> ReconciliationLog:
    started = time.perf_counter()
    # Must be the first statement of the transaction for the isolation level to apply.
    await session.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
    if not await session.scalar(text('SELECT pg_try_advisory_xact_lock(:id)'), {'id': ADVISORY_LOCK_ID}):
        await session.rollback()
        raise ReconciliationAlreadyRunning

    unbalanced = [_row(row) for row in await session.execute(UNBALANCED_TRANSACTIONS, {'limit': MAX_REPORTED})]
    drift = [_row(row) for row in await session.execute(WALLET_DRIFT, {'limit': MAX_REPORTED})]
    global_net = Decimal(await session.scalar(GLOBAL_NET))
    accounts_checked = await session.scalar(select(func.count()).select_from(Account))
    transactions_checked = await session.scalar(select(func.count()).select_from(Transaction))

    mismatches = len(unbalanced) + len(drift) + (1 if global_net != 0 else 0)
    log = ReconciliationLog(
        status='ok' if mismatches == 0 else 'mismatch',
        accounts_checked=accounts_checked,
        transactions_checked=transactions_checked,
        mismatches_found=mismatches,
        details={
            'unbalanced_transactions': unbalanced,
            'wallet_balance_drift': drift,
            'global_net': str(global_net),
        },
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    session.add(log)
    await session.commit()

    RECONCILIATION_MISMATCHES.set(mismatches)
    log_method = logger.info if mismatches == 0 else logger.error
    log_method('reconciliation_finished', status=log.status, mismatches=mismatches, duration_ms=log.duration_ms)
    return log


def _row(row: Any) -> dict[str, str]:
    return {key: str(value) for key, value in row._mapping.items()}
