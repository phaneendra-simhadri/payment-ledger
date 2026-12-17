"""Reconciliation: independently audit the ledger.

The database constraints should make every check below impossible to fail. Reconciliation is
the independent auditor that proves it, and it catches anything the constraints cannot see,
such as someone editing a cached balance by hand. Checks:

  1. unbalanced transactions   - credits != debits, or fewer than two entries
  2. balance drift             - a wallet's cached balance != the sum of its ledger entries
  3. negative wallets          - a wallet whose ledger balance is below zero (same query as 2)
  4. global conservation       - the sum of every entry in the ledger must be exactly 0:
                                 money is only ever moved, never created or destroyed
  5. running balances          - each wallet entry's balance_after must equal the sum of the
                                 wallet's entries up to and including it (in seq order). This
                                 catches a missing or altered entry anywhere in the history,
                                 not just a wrong final total
  6. payout clearing           - each currency's clearing account must hold exactly the sum of
                                 its pending payouts: money in flight is fully accounted for
  7. payout <-> ledger         - a settled payout is closed by a settlement, a failed one by a
                                 reversal, both for the payout's amount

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

RUNNING_BALANCE_BREAKS = text("""
    SELECT account_id::text AS account_id, seq, balance_after, expected
      FROM (SELECT e.account_id, e.seq, e.balance_after,
                   SUM(CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END)
                       OVER (PARTITION BY e.account_id ORDER BY e.seq) AS expected
              FROM ledger_entries e
              JOIN accounts a ON a.id = e.account_id
             WHERE a.account_type = 'user_wallet') chained
     WHERE balance_after IS DISTINCT FROM expected
     ORDER BY account_id, seq
     LIMIT :limit
""")

PAYOUT_CLEARING_MISMATCH = text("""
    SELECT currency, clearing_balance, pending_payouts
      FROM (SELECT a.currency,
                   COALESCE((SELECT SUM(CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END)
                               FROM ledger_entries e WHERE e.account_id = a.id), 0) AS clearing_balance,
                   COALESCE((SELECT SUM(p.amount)
                               FROM payouts p WHERE p.currency = a.currency AND p.status = 'pending'), 0) AS pending_payouts
              FROM accounts a
             WHERE a.account_type = 'payout_clearing') per_currency
     WHERE clearing_balance <> pending_payouts
""")

PAYOUT_LEDGER_MISMATCH = text("""
    SELECT p.id::text AS payout_id, p.status, t.type AS closing_type, t.amount AS closing_amount
      FROM payouts p
      JOIN transactions t ON t.id = p.resolution_transaction_id
     WHERE (p.status = 'settled' AND t.type <> 'payout_settlement')
        OR (p.status = 'failed' AND t.type <> 'payout_reversal')
        OR t.amount <> p.amount
     LIMIT :limit
""")

GLOBAL_NET = text("""
    SELECT COALESCE(SUM(CASE WHEN direction = 'credit' THEN amount ELSE -amount END), 0) FROM ledger_entries
""")


class ReconciliationAlreadyRunning(Exception):
    pass


async def run_reconciliation(session: AsyncSession) -> ReconciliationLog:
    started = time.perf_counter()
    if session.in_transaction():
        # The isolation level can only be chosen before the transaction's first statement. On a
        # used session it would be silently ignored, and the checks could see different moments.
        raise RuntimeError('run_reconciliation needs a session that has not run anything yet')
    await session.connection(execution_options={'isolation_level': 'REPEATABLE READ'})
    if not await session.scalar(text('SELECT pg_try_advisory_xact_lock(:id)'), {'id': ADVISORY_LOCK_ID}):
        await session.rollback()
        raise ReconciliationAlreadyRunning
    # A full audit legitimately runs longer than the API's per-statement limit.
    await session.execute(text("SELECT set_config('statement_timeout', '0', true)"))

    unbalanced = [_row(row) for row in await session.execute(UNBALANCED_TRANSACTIONS, {'limit': MAX_REPORTED})]
    drift = [_row(row) for row in await session.execute(WALLET_DRIFT, {'limit': MAX_REPORTED})]
    running = [_row(row) for row in await session.execute(RUNNING_BALANCE_BREAKS, {'limit': MAX_REPORTED})]
    clearing = [_row(row) for row in await session.execute(PAYOUT_CLEARING_MISMATCH)]
    payouts = [_row(row) for row in await session.execute(PAYOUT_LEDGER_MISMATCH, {'limit': MAX_REPORTED})]
    global_net = Decimal(await session.scalar(GLOBAL_NET))
    accounts_checked = await session.scalar(select(func.count()).select_from(Account))
    transactions_checked = await session.scalar(select(func.count()).select_from(Transaction))

    mismatches = len(unbalanced) + len(drift) + len(running) + len(clearing) + len(payouts) + (1 if global_net != 0 else 0)
    log = ReconciliationLog(
        status='ok' if mismatches == 0 else 'mismatch',
        accounts_checked=accounts_checked,
        transactions_checked=transactions_checked,
        mismatches_found=mismatches,
        details={
            'unbalanced_transactions': unbalanced,
            'wallet_balance_drift': drift,
            'running_balance_breaks': running,
            'payout_clearing_mismatch': clearing,
            'payout_ledger_mismatch': payouts,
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
