"""Payouts that settle later, and a running balance on every wallet entry.

1. Payouts. A withdrawal no longer leaves the platform instantly. Real bank transfers take
   time and can bounce, so a withdrawal now moves the money from the wallet into a
   `payout_clearing` account (one per currency) and opens a payout in state `pending`.
   The bank's answer later moves it on:

       settled:  clearing -> system_bank   (the money really left)
       failed:   clearing -> wallet        (the bank returned it; the user gets it back)

   The ledger stays append-only: each step is a new transaction. The mutable part, the
   payout's status, lives in its own table, guarded by CHECK constraints so the status
   can never disagree with the ledger.

2. `ledger_entries.seq`: a global, ever-increasing number given to each entry when it is
   inserted. A wallet's entries are always inserted while its row is locked, so ordering by
   `seq` is exactly the order in which the wallet's balance changed. (`created_at` is not:
   it is the time a transaction started, and a transaction that started first can commit
   second.) History pages use `seq` as their cursor.

3. `ledger_entries.balance_after`: the wallet balance right after the entry, like the
   running balance on a bank statement. Reconciliation re-derives it, so a missing or
   altered entry anywhere in a wallet's history is detected, not just a wrong final total.
   It is NULL for system accounts, whose rows are never locked.

Existing entries are numbered in (created_at, id) order and their running balances are
backfilled, so the migration works on a database that already holds money.

Revision ID: 0002_payouts_running_balances
Revises: 0001_initial_schema
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = '0002_payouts_running_balances'
down_revision = '0001_initial_schema'
branch_labels = None
depends_on = None

SUPPORTED_CURRENCIES = ('INR', 'USD')
SIGNED_AMOUNT = "CASE WHEN e.direction = 'credit' THEN e.amount ELSE -e.amount END"


def upgrade() -> None:
    # --- New account type and transaction types --------------------------------------------
    op.drop_constraint('ck_accounts_type', 'accounts', type_='check')
    op.create_check_constraint(
        'ck_accounts_type', 'accounts', "account_type IN ('user_wallet', 'system_bank', 'payout_clearing')"
    )
    op.drop_constraint('ck_transactions_type', 'transactions', type_='check')
    op.create_check_constraint(
        'ck_transactions_type', 'transactions',
        "type IN ('deposit', 'withdrawal', 'transfer', 'payout_settlement', 'payout_reversal')",
    )
    for code in SUPPORTED_CURRENCIES:
        op.execute(f"INSERT INTO accounts (account_type, currency) VALUES ('payout_clearing', '{code}')")

    # --- Payouts -------------------------------------------------------------------------------
    op.create_table(
        'payouts',
        sa.Column('id', UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()')),
        sa.Column('user_id', UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('account_id', UUID(as_uuid=True), sa.ForeignKey('accounts.id'), nullable=False),
        sa.Column('amount', sa.Numeric(18, 2), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False),
        sa.Column('status', sa.String(10), nullable=False, server_default='pending'),
        # The withdrawal that opened the payout, and the settlement or reversal that closed it.
        sa.Column('withdrawal_transaction_id', UUID(as_uuid=True), sa.ForeignKey('transactions.id'), nullable=False),
        sa.Column('resolution_transaction_id', UUID(as_uuid=True), sa.ForeignKey('transactions.id'), nullable=True),
        sa.Column('failure_reason', sa.String(200), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'settled', 'failed')", name='ck_payouts_status'),
        sa.CheckConstraint('amount > 0', name='ck_payouts_amount_positive'),
        # The status can never disagree with the ledger: a pending payout has no closing
        # transaction, a resolved one always has exactly one, and only failures carry a reason.
        sa.CheckConstraint("(status = 'pending') = (resolution_transaction_id IS NULL)", name='ck_payouts_resolution'),
        sa.CheckConstraint("(status = 'pending') = (resolved_at IS NULL)", name='ck_payouts_resolved_at'),
        sa.CheckConstraint("(status = 'failed') = (failure_reason IS NOT NULL)", name='ck_payouts_failure_reason'),
        sa.UniqueConstraint('withdrawal_transaction_id', name='uq_payouts_withdrawal_transaction'),
        sa.UniqueConstraint('resolution_transaction_id', name='uq_payouts_resolution_transaction'),
    )
    op.create_index('ix_payouts_user_created', 'payouts', ['user_id', 'created_at'])
    # The bank simulator and the reconciliation job only look for pending payouts.
    op.create_index(
        'ix_payouts_pending', 'payouts', ['created_at'], postgresql_where=sa.text("status = 'pending'")
    )

    # --- Entry sequence and running balances -----------------------------------------------------
    op.add_column('ledger_entries', sa.Column('seq', sa.BigInteger(), nullable=True))
    op.add_column('ledger_entries', sa.Column('balance_after', sa.Numeric(18, 2), nullable=True))

    # The backfill has to UPDATE existing entries, which the append-only trigger forbids. The
    # migration runs in one transaction, so nothing else can write while the trigger is off.
    op.execute('ALTER TABLE ledger_entries DISABLE TRIGGER ledger_entries_append_only')
    op.execute("""
        UPDATE ledger_entries e
           SET seq = numbered.n
          FROM (SELECT id, row_number() OVER (ORDER BY created_at, id) AS n FROM ledger_entries) numbered
         WHERE e.id = numbered.id
    """)
    op.execute(f"""
        UPDATE ledger_entries target
           SET balance_after = running.total
          FROM (SELECT e.id,
                       SUM({SIGNED_AMOUNT}) OVER (PARTITION BY e.account_id ORDER BY e.seq) AS total
                  FROM ledger_entries e
                  JOIN accounts a ON a.id = e.account_id
                 WHERE a.account_type = 'user_wallet') running
         WHERE target.id = running.id
    """)
    op.execute('ALTER TABLE ledger_entries ENABLE TRIGGER ledger_entries_append_only')

    op.alter_column('ledger_entries', 'seq', nullable=False)
    op.execute('ALTER TABLE ledger_entries ALTER COLUMN seq ADD GENERATED ALWAYS AS IDENTITY')
    op.execute("""
        SELECT setval(pg_get_serial_sequence('ledger_entries', 'seq'),
                      COALESCE((SELECT MAX(seq) FROM ledger_entries), 0) + 1, false)
    """)
    op.create_index('uq_ledger_entries_seq', 'ledger_entries', ['seq'], unique=True)

    # History pages walk an account's entries by seq, newest first.
    op.drop_index('ix_ledger_entries_account_created', table_name='ledger_entries')
    op.create_index('ix_ledger_entries_account_seq', 'ledger_entries', ['account_id', 'seq'])


def downgrade() -> None:
    # Only possible while no payout has been made: 0001 has no place for that history.
    op.drop_index('ix_ledger_entries_account_seq', table_name='ledger_entries')
    op.create_index('ix_ledger_entries_account_created', 'ledger_entries', ['account_id', 'created_at', 'id'])
    op.drop_index('uq_ledger_entries_seq', table_name='ledger_entries')
    op.drop_column('ledger_entries', 'balance_after')
    op.drop_column('ledger_entries', 'seq')

    op.drop_table('payouts')
    op.execute("DELETE FROM accounts WHERE account_type = 'payout_clearing'")
    op.drop_constraint('ck_transactions_type', 'transactions', type_='check')
    op.create_check_constraint('ck_transactions_type', 'transactions', "type IN ('deposit', 'withdrawal', 'transfer')")
    op.drop_constraint('ck_accounts_type', 'accounts', type_='check')
    op.create_check_constraint('ck_accounts_type', 'accounts', "account_type IN ('user_wallet', 'system_bank')")
