"""Payment ledger schema.

The most important rules live here, in the database, so that no application bug can
break them:

  1. Wallet balances can never be negative            (CHECK constraint on accounts)
  2. Ledger entries are append-only                    (trigger rejects UPDATE/DELETE)
  3. Every transaction is balanced: debits == credits  (deferred constraint trigger, checked at COMMIT)
  4. An idempotency key is used at most once per user  (UNIQUE constraint)

Revision ID: 0001_initial_schema
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = '0001_initial_schema'
down_revision = None
branch_labels = None
depends_on = None

SUPPORTED_CURRENCIES = ('INR', 'USD')


def _id_column() -> sa.Column:
    return sa.Column('id', UUID(as_uuid=True), primary_key=True, server_default=sa.text('gen_random_uuid()'))


def _created_at_column(name: str = 'created_at') -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    currency_list = ', '.join(f"'{code}'" for code in SUPPORTED_CURRENCIES)

    op.create_table(
        'users',
        _id_column(),
        sa.Column('email', sa.String(255), nullable=False),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('password_hash', sa.String(100), nullable=False),
        _created_at_column(),
        sa.UniqueConstraint('email', name='uq_users_email'),
    )

    op.create_table(
        'accounts',
        _id_column(),
        sa.Column('owner_id', UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('account_type', sa.String(20), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False),
        sa.Column('balance', sa.Numeric(18, 2), nullable=False, server_default='0'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        _created_at_column(),
        sa.CheckConstraint("account_type IN ('user_wallet', 'system_bank')", name='ck_accounts_type'),
        sa.CheckConstraint(f'currency IN ({currency_list})', name='ck_accounts_currency'),
        # Wallets have an owner; system accounts do not.
        sa.CheckConstraint("(account_type = 'user_wallet') = (owner_id IS NOT NULL)", name='ck_accounts_owner'),
        # The last line of defence against overdrafts.
        sa.CheckConstraint("account_type <> 'user_wallet' OR balance >= 0", name='ck_accounts_wallet_not_negative'),
        # One wallet per user per currency.
        sa.UniqueConstraint('owner_id', 'currency', name='uq_accounts_owner_currency'),
    )
    # Exactly one system account of each type per currency.
    op.create_index(
        'uq_accounts_system_type_currency', 'accounts', ['account_type', 'currency'],
        unique=True, postgresql_where=sa.text('owner_id IS NULL'),
    )

    op.create_table(
        'transactions',
        _id_column(),
        sa.Column('initiated_by', UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('idempotency_key', sa.String(64), nullable=False),
        sa.Column('request_hash', sa.String(64), nullable=False),
        sa.Column('type', sa.String(20), nullable=False),
        sa.Column('amount', sa.Numeric(18, 2), nullable=False),
        sa.Column('currency', sa.String(3), nullable=False),
        sa.Column('description', sa.String(140), nullable=True),
        _created_at_column(),
        sa.CheckConstraint("type IN ('deposit', 'withdrawal', 'transfer')", name='ck_transactions_type'),
        sa.CheckConstraint('amount > 0', name='ck_transactions_amount_positive'),
        sa.CheckConstraint(f'currency IN ({currency_list})', name='ck_transactions_currency'),
        # Idempotency keys are scoped per user: two users can pick the same key independently.
        sa.UniqueConstraint('initiated_by', 'idempotency_key', name='uq_transactions_idempotency'),
    )

    op.create_table(
        'ledger_entries',
        _id_column(),
        sa.Column('transaction_id', UUID(as_uuid=True), sa.ForeignKey('transactions.id'), nullable=False),
        sa.Column('account_id', UUID(as_uuid=True), sa.ForeignKey('accounts.id'), nullable=False),
        sa.Column('direction', sa.String(6), nullable=False),
        sa.Column('amount', sa.Numeric(18, 2), nullable=False),
        _created_at_column(),
        sa.CheckConstraint("direction IN ('debit', 'credit')", name='ck_ledger_entries_direction'),
        sa.CheckConstraint('amount > 0', name='ck_ledger_entries_amount_positive'),
    )
    # Account history (ORDER BY created_at DESC, id DESC: read this index backwards) and balance
    # recomputation both scan entries by account.
    op.create_index('ix_ledger_entries_account_created', 'ledger_entries', ['account_id', 'created_at', 'id'])
    op.create_index('ix_ledger_entries_transaction', 'ledger_entries', ['transaction_id'])

    op.create_table(
        'webhook_deliveries',
        _id_column(),
        sa.Column('transaction_id', UUID(as_uuid=True), sa.ForeignKey('transactions.id'), nullable=False),
        sa.Column('event_type', sa.String(50), nullable=False),
        sa.Column('target_url', sa.Text(), nullable=False),
        sa.Column('payload', JSONB(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='pending'),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
        _created_at_column(),
        sa.CheckConstraint("status IN ('pending', 'delivered', 'dead')", name='ck_webhook_deliveries_status'),
    )
    # The worker only ever looks for pending rows that are due; keep that index small.
    op.create_index(
        'ix_webhook_deliveries_due', 'webhook_deliveries', ['next_attempt_at'],
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        'reconciliation_logs',
        _id_column(),
        _created_at_column('run_at'),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('accounts_checked', sa.Integer(), nullable=False),
        sa.Column('transactions_checked', sa.Integer(), nullable=False),
        sa.Column('mismatches_found', sa.Integer(), nullable=False),
        sa.Column('details', JSONB(), nullable=False),
        sa.Column('duration_ms', sa.Integer(), nullable=False),
        sa.CheckConstraint("status IN ('ok', 'mismatch')", name='ck_reconciliation_logs_status'),
    )

    # --- Rule 2: the ledger is append-only --------------------------------------------------
    op.execute("""
        CREATE FUNCTION reject_ledger_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$;
    """)
    for table in ('ledger_entries', 'transactions'):
        op.execute(f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();
        """)

    # --- Rule 3: every transaction balances, checked when the database transaction commits ----
    # DEFERRABLE INITIALLY DEFERRED postpones the check to COMMIT, after all entries of the
    # transaction have been inserted. It fires for new transactions (so one with no entries is
    # rejected) and for new entries (so a stray entry cannot unbalance an old transaction).
    op.execute("""
        CREATE FUNCTION assert_transaction_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            txn_id uuid;
            net numeric;
            entry_count integer;
        BEGIN
            IF TG_TABLE_NAME = 'transactions' THEN
                txn_id := NEW.id;
            ELSE
                txn_id := NEW.transaction_id;
            END IF;

            SELECT COALESCE(SUM(CASE WHEN direction = 'credit' THEN amount ELSE -amount END), 0), COUNT(*)
              INTO net, entry_count
              FROM ledger_entries
             WHERE transaction_id = txn_id;

            IF entry_count < 2 OR net <> 0 THEN
                RAISE EXCEPTION 'transaction % is unbalanced: % entries, net %', txn_id, entry_count, net
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    for table in ('transactions', 'ledger_entries'):
        op.execute(f"""
            CREATE CONSTRAINT TRIGGER {table}_balanced
            AFTER INSERT ON {table}
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION assert_transaction_balanced();
        """)

    # --- Seed the platform's system accounts ----------------------------------------------------
    for code in SUPPORTED_CURRENCIES:
        op.execute(f"INSERT INTO accounts (account_type, currency) VALUES ('system_bank', '{code}')")


def downgrade() -> None:
    op.drop_table('reconciliation_logs')
    op.drop_table('webhook_deliveries')
    op.drop_table('ledger_entries')
    op.drop_table('transactions')
    op.drop_table('accounts')
    op.drop_table('users')
    op.execute('DROP FUNCTION IF EXISTS assert_transaction_balanced()')
    op.execute('DROP FUNCTION IF EXISTS reject_ledger_mutation()')
