"""Reconciliation independently re-derives every balance and checks the ledger's invariants."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.database import SessionLocal
from app.jobs.reconciliation import ADVISORY_LOCK_ID, ReconciliationAlreadyRunning, run_reconciliation
from tests.helpers import API, funded_user, register, transfer, withdraw

ADMIN = {'X-Admin-Key': 'test-admin-key'}


async def test_clean_ledger_reconciles(client):
    alice = await funded_user(client, 'Alice', '500.00')
    bob = await register(client, 'Bob')
    await transfer(client, alice, bob.wallet_id, '120.00')
    await withdraw(client, alice, '30.00')

    async with SessionLocal() as session:
        report = await run_reconciliation(session)

    assert report.status == 'ok'
    assert report.mismatches_found == 0
    assert report.transactions_checked == 3
    assert report.details['global_net'] == '0.00'


async def test_reconciliation_catches_a_tampered_cached_balance(client):
    alice = await funded_user(client, 'Alice', '100.00')
    async with SessionLocal() as session:
        # Someone "fixes" a balance by hand, bypassing the ledger.
        await session.execute(text('UPDATE accounts SET balance = balance + 50 WHERE id = :id'), {'id': alice.wallet_id})
        await session.commit()

    async with SessionLocal() as session:
        report = await run_reconciliation(session)

    assert report.status == 'mismatch'
    assert report.mismatches_found == 1
    [drift] = report.details['wallet_balance_drift']
    assert drift == {'account_id': alice.wallet_id, 'cached': '150.00', 'ledger': '100.00'}


async def test_only_one_reconciliation_runs_at_a_time(client):
    async with SessionLocal() as holder:
        await holder.execute(text('SELECT pg_advisory_xact_lock(:id)'), {'id': ADVISORY_LOCK_ID})
        async with SessionLocal() as session:
            with pytest.raises(ReconciliationAlreadyRunning):
                await run_reconciliation(session)
        await holder.rollback()


async def test_admin_api_requires_the_admin_key(client):
    assert (await client.post(f'{API}/admin/reconciliations')).status_code == 403
    assert (await client.post(f'{API}/admin/reconciliations', headers={'X-Admin-Key': 'wrong'})).status_code == 403
    # A normal user's token is not an admin key.
    alice = await register(client, 'Alice')
    assert (await client.post(f'{API}/admin/reconciliations', headers=alice.headers)).status_code == 403


async def test_admin_can_run_and_read_reconciliation(client):
    assert (await client.get(f'{API}/admin/reconciliations/latest', headers=ADMIN)).status_code == 404

    await funded_user(client, 'Alice', '10.00')
    run = await client.post(f'{API}/admin/reconciliations', headers=ADMIN)
    assert run.status_code == 200
    assert run.json()['status'] == 'ok'

    latest = await client.get(f'{API}/admin/reconciliations/latest', headers=ADMIN)
    assert latest.status_code == 200
    assert latest.json()['id'] == run.json()['id']


async def test_reconciliation_catches_a_broken_running_balance(client):
    alice = await funded_user(client, 'Alice', '100.00')
    bob = await register(client, 'Bob')
    await transfer(client, alice, bob.wallet_id, '10.00')
    await transfer(client, alice, bob.wallet_id, '20.00')
    async with SessionLocal() as session:
        # Someone with direct database access rewrites one line of Alice's statement.
        await session.execute(text('ALTER TABLE ledger_entries DISABLE TRIGGER ledger_entries_append_only'))
        seq = await session.scalar(
            text("SELECT seq FROM ledger_entries WHERE account_id = :id AND amount = 10.00"), {'id': alice.wallet_id}
        )
        await session.execute(text('UPDATE ledger_entries SET balance_after = 95.00 WHERE seq = :seq'), {'seq': seq})
        await session.execute(text('ALTER TABLE ledger_entries ENABLE TRIGGER ledger_entries_append_only'))
        await session.commit()

    async with SessionLocal() as session:
        report = await run_reconciliation(session)

    assert report.status == 'mismatch'
    [broken] = report.details['running_balance_breaks']
    assert broken == {'account_id': alice.wallet_id, 'seq': str(seq), 'balance_after': '95.00', 'expected': '90.00'}
    assert report.details['wallet_balance_drift'] == []  # the final total is still right: only the chain check sees it


async def test_reconciliation_catches_payout_clearing_that_does_not_match_pending_payouts(client):
    alice = await funded_user(client, 'Alice', '100.00')
    await withdraw(client, alice, '30.00')
    async with SessionLocal() as session:
        # A pending payout appears that no money ever moved for.
        await session.execute(text("""
            INSERT INTO payouts (user_id, account_id, amount, currency, withdrawal_transaction_id)
            SELECT a.owner_id, a.id, 12.00, 'INR', (SELECT id FROM transactions WHERE type = 'deposit')
              FROM accounts a WHERE a.id = :id"""), {'id': alice.wallet_id})
        await session.commit()

    async with SessionLocal() as session:
        report = await run_reconciliation(session)

    assert report.details['payout_clearing_mismatch'] == [
        {'currency': 'INR', 'clearing_balance': '30.00', 'pending_payouts': '42.00'}
    ]


async def test_reconciliation_catches_a_payout_status_that_contradicts_the_ledger(client):
    alice = await funded_user(client, 'Alice', '100.00')
    payout_id = (await withdraw(client, alice, '30.00')).json()['payout']['payout_id']
    await client.post(f'{API}/admin/payouts/{payout_id}/settle', headers=ADMIN)
    async with SessionLocal() as session:
        # The money left the platform, but someone marks the payout as returned.
        await session.execute(
            text("UPDATE payouts SET status = 'failed', failure_reason = 'edited' WHERE id = :id"), {'id': payout_id}
        )
        await session.commit()

    async with SessionLocal() as session:
        report = await run_reconciliation(session)

    [mismatch] = report.details['payout_ledger_mismatch']
    assert mismatch['payout_id'] == payout_id and mismatch['closing_type'] == 'payout_settlement'


async def test_reconciliation_catches_money_created_from_nothing(client):
    alice = await funded_user(client, 'Alice', '100.00')
    await withdraw(client, alice, '30.00')
    async with SessionLocal() as session:
        # With the balance trigger off, someone adds a credit that has no matching debit.
        await session.execute(text('ALTER TABLE ledger_entries DISABLE TRIGGER ledger_entries_balanced'))
        deposit_id = await session.scalar(text("SELECT id::text FROM transactions WHERE type = 'deposit'"))
        await session.execute(text("""
            INSERT INTO ledger_entries (transaction_id, account_id, direction, amount)
            SELECT CAST(:id AS uuid), id, 'credit', 5.00 FROM accounts WHERE account_type = 'system_bank' AND currency = 'INR'
            """), {'id': deposit_id})
        await session.execute(text('ALTER TABLE ledger_entries ENABLE TRIGGER ledger_entries_balanced'))
        await session.commit()

    async with SessionLocal() as session:
        report = await run_reconciliation(session)

    assert report.status == 'mismatch'
    assert report.details['global_net'] == '5.00'  # the books no longer sum to zero...
    assert report.details['unbalanced_transactions'] == [  # ...and this is the transaction to look at
        {'transaction_id': deposit_id, 'entries': '3', 'net': '5.00'}
    ]
    assert report.mismatches_found == 2  # no wallet or payout is involved, so no other check sees it


async def test_reconciliation_catches_transactions_whose_entries_are_gone(client):
    await funded_user(client, 'Alice', '100.00')
    async with SessionLocal() as session:
        # TRUNCATE does not fire the append-only row trigger, so the database allows this.
        await session.execute(text('TRUNCATE ledger_entries'))
        await session.commit()

    async with SessionLocal() as session:
        report = await run_reconciliation(session)

    assert report.status == 'mismatch'
    assert report.details['global_net'] == '0'  # an empty ledger still sums to zero: the global check is blind here
    [emptied] = report.details['unbalanced_transactions']
    assert (emptied['entries'], emptied['net']) == ('0', '0')


async def test_reconciliation_refuses_a_session_that_already_ran_a_query():
    """Its REPEATABLE READ snapshot can only be set up on a fresh transaction."""
    async with SessionLocal() as session:
        await session.execute(text('SELECT 1'))
        with pytest.raises(RuntimeError, match='has not run anything'):
            await run_reconciliation(session)
