"""Posting money movements to the ledger. This is the heart of the system.

Every deposit, withdrawal and transfer goes through `_post`, which runs ONE database
transaction that does, in order:

  1. Idempotency fast path: if this key already produced a transaction, return it.
  2. Lock the user wallets involved, with SELECT ... ORDER BY id FOR NO KEY UPDATE.
     Locking in a fixed order (by id) means two transfers A->B and B->A cannot deadlock:
     both lock the lower id first, so one simply waits for the other.
  3. Check the idempotency key again, now that we hold the locks. A concurrent request with
     the same key locks the same wallet, so it has either committed (we replay it) or is
     waiting behind us.
  4. Validate: ownership, recipient, currency, sufficient funds. Funds are read from the
     locked row, so nobody can spend them between our check and our write.
  5. Write the transaction header and two ledger entries (one debit, one credit), update the
     cached wallet balances, and record the webhook event in the outbox.
  6. COMMIT. At this moment the database itself re-checks that debits == credits (deferred
     trigger) and that no wallet went negative (CHECK constraint).

System accounts (the bank) are never locked. They take part in almost every deposit and
withdrawal, so locking them would make all of those requests wait on one row. They have no
balance limit to protect, so no lock is needed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain import SYSTEM_BANK, USER_WALLET, format_money
from app.errors import ApiError
from app.models import Account, LedgerEntry, Transaction, User
from app.schemas.transaction import DepositRequest, EntryOut, TransactionOut, TransferRequest, WithdrawalRequest
from app.services.idempotency import find_previous, request_fingerprint
from app.services.metrics import LEDGER_TRANSACTIONS
from app.services.webhooks import enqueue_event


@dataclass(frozen=True)
class PostingResult:
    transaction: TransactionOut
    replayed: bool  # True when an earlier request with the same idempotency key already did the work


# --- Public operations ---------------------------------------------------------------------


async def deposit(session: AsyncSession, user: User, key: str, request: DepositRequest) -> PostingResult:
    """Money arrives from outside (simulated card or bank top-up): bank -> wallet."""
    return await _post(
        session, user=user, key=key, tx_type='deposit',
        fingerprint=_fingerprint('deposit', request),
        debit_account_id=await _system_bank_id(session, request.currency),
        credit_account_id=request.account_id,
        owned_account_id=request.account_id,
        amount=request.amount, currency=request.currency, description=None,
    )


async def withdraw(session: AsyncSession, user: User, key: str, request: WithdrawalRequest) -> PostingResult:
    """Money leaves to the user's bank: wallet -> bank."""
    return await _post(
        session, user=user, key=key, tx_type='withdrawal',
        fingerprint=_fingerprint('withdrawal', request),
        debit_account_id=request.account_id,
        credit_account_id=await _system_bank_id(session, request.currency),
        owned_account_id=request.account_id,
        amount=request.amount, currency=request.currency, description=None,
    )


async def transfer(session: AsyncSession, user: User, key: str, request: TransferRequest) -> PostingResult:
    """Wallet -> another user's wallet."""
    if request.from_account_id == request.to_account_id:
        raise ApiError(422, 'SAME_ACCOUNT', 'Cannot transfer money to the same account')
    return await _post(
        session, user=user, key=key, tx_type='transfer',
        fingerprint=_fingerprint('transfer', request),
        debit_account_id=request.from_account_id,
        credit_account_id=request.to_account_id,
        owned_account_id=request.from_account_id,
        amount=request.amount, currency=request.currency, description=request.description,
    )


# --- The posting engine ----------------------------------------------------------------------


async def _post(
    session: AsyncSession,
    *,
    user: User,
    key: str,
    tx_type: str,
    fingerprint: str,
    debit_account_id: UUID,
    credit_account_id: UUID,
    owned_account_id: UUID,
    amount: Decimal,
    currency: str,
    description: str | None,
) -> PostingResult:
    # Read the id once. A rollback expires ORM objects, and reading an expired attribute would
    # trigger a lazy database load, which async SQLAlchemy does not allow.
    user_id = user.id
    try:
        # 1. Fast path for retries.
        previous = await find_previous(session, user_id, key, fingerprint)
        if previous is not None:
            return await _replay(session, previous)

        # 2. Lock the wallets in id order.
        accounts = await _lock_accounts(session, [debit_account_id, credit_account_id])

        # 3. A concurrent request with the same key may have committed while we waited for the lock.
        previous = await find_previous(session, user_id, key, fingerprint)
        if previous is not None:
            return await _replay(session, previous)

        # 4. Validate against the locked rows.
        debit, credit = _validate(
            accounts, user_id=user_id, tx_type=tx_type,
            debit_account_id=debit_account_id, credit_account_id=credit_account_id,
            owned_account_id=owned_account_id, amount=amount, currency=currency,
        )

        # 5. Write.
        transaction = Transaction(
            initiated_by=user_id, idempotency_key=key, request_hash=fingerprint,
            type=tx_type, amount=amount, currency=currency, description=description,
        )
        session.add(transaction)
        try:
            await session.flush()
        except IntegrityError:
            # Same key, but a request on different wallets (so it did not wait on our locks)
            # inserted it first. Hand back its result, or 409 if it was a different request.
            await session.rollback()
            previous = await find_previous(session, user_id, key, fingerprint)
            if previous is None:
                raise
            return await _replay(session, previous)

        entries = [
            LedgerEntry(transaction_id=transaction.id, account_id=debit.id, direction='debit', amount=amount),
            LedgerEntry(transaction_id=transaction.id, account_id=credit.id, direction='credit', amount=amount),
        ]
        session.add_all(entries)
        if debit.account_type == USER_WALLET:
            debit.balance -= amount
        if credit.account_type == USER_WALLET:
            credit.balance += amount

        result = transaction_out(transaction, entries)
        enqueue_event(
            session, transaction_id=transaction.id, event_type=f'{tx_type}.completed',
            data=result.model_dump(mode='json'),
        )

        # 6. Commit. The database re-checks balance and non-negativity here.
        await session.commit()
    except ApiError:
        LEDGER_TRANSACTIONS.labels(tx_type, 'rejected').inc()
        raise

    LEDGER_TRANSACTIONS.labels(tx_type, 'created').inc()
    return PostingResult(result, replayed=False)


async def _lock_accounts(session: AsyncSession, account_ids: Iterable[UUID]) -> dict[UUID, Account]:
    ids = list(set(account_ids))
    wallets = await session.scalars(
        select(Account)
        .where(Account.id.in_(ids), Account.account_type == USER_WALLET)
        .order_by(Account.id)                 # fixed lock order -> no deadlocks
        .with_for_update(key_share=True)      # FOR NO KEY UPDATE: we update `balance`, never the key
        .execution_options(populate_existing=True)  # use the freshly locked row, not a cached copy
    )
    system_accounts = await session.scalars(
        select(Account).where(Account.id.in_(ids), Account.account_type != USER_WALLET)
    )
    return {account.id: account for account in [*wallets, *system_accounts]}


def _validate(
    accounts: dict[UUID, Account],
    *,
    user_id: UUID,
    tx_type: str,
    debit_account_id: UUID,
    credit_account_id: UUID,
    owned_account_id: UUID,
    amount: Decimal,
    currency: str,
) -> tuple[Account, Account]:
    owned = accounts.get(owned_account_id)
    # Someone else's wallet gets the same 404 as a missing one, so ids cannot be probed.
    if owned is None or owned.owner_id != user_id:
        raise ApiError(404, 'ACCOUNT_NOT_FOUND', 'Account not found')
    if not owned.is_active:
        raise ApiError(422, 'ACCOUNT_INACTIVE', 'This account is not active')

    other_id = credit_account_id if owned_account_id == debit_account_id else debit_account_id
    other = accounts.get(other_id)
    if tx_type == 'transfer':
        if other is None or other.account_type != USER_WALLET or not other.is_active:
            raise ApiError(404, 'RECIPIENT_NOT_FOUND', 'Recipient account not found')
    elif other is None:
        raise RuntimeError(f'system account {other_id} disappeared')

    if owned.currency != currency or other.currency != currency:
        raise ApiError(422, 'CURRENCY_MISMATCH', f'Both accounts must hold {currency}')

    debit = accounts[debit_account_id]
    if debit.account_type == USER_WALLET and debit.balance < amount:
        raise ApiError(422, 'INSUFFICIENT_FUNDS', 'Insufficient funds')
    return debit, accounts[credit_account_id]


async def _replay(session: AsyncSession, transaction: Transaction) -> PostingResult:
    entries = list(await session.scalars(select(LedgerEntry).where(LedgerEntry.transaction_id == transaction.id)))
    result = transaction_out(transaction, entries)  # build before rollback expires the objects
    # A replay changes nothing. Rolling back ends the transaction and releases any locks we took.
    await session.rollback()
    LEDGER_TRANSACTIONS.labels(result.type, 'replayed').inc()
    return PostingResult(result, replayed=True)


async def _system_bank_id(session: AsyncSession, currency: str) -> UUID:
    bank_id = await session.scalar(
        select(Account.id).where(Account.account_type == SYSTEM_BANK, Account.currency == currency)
    )
    if bank_id is None:
        raise RuntimeError(f'No system bank account for {currency}. Run the database migrations.')
    return bank_id


def _fingerprint(operation: str, request: DepositRequest | WithdrawalRequest | TransferRequest) -> str:
    payload = request.model_dump(mode='json')
    payload['amount'] = format_money(request.amount)  # "50" and "50.00" are the same request
    return request_fingerprint(operation, payload)


def transaction_out(transaction: Transaction, entries: list[LedgerEntry]) -> TransactionOut:
    ordered = sorted(entries, key=lambda entry: entry.direction != 'debit')  # debit first
    return TransactionOut(
        transaction_id=transaction.id,
        type=transaction.type,
        amount=format_money(transaction.amount),
        currency=transaction.currency,
        description=transaction.description,
        entries=[
            EntryOut(account_id=entry.account_id, direction=entry.direction, amount=format_money(entry.amount))
            for entry in ordered
        ],
        created_at=transaction.created_at,
    )
