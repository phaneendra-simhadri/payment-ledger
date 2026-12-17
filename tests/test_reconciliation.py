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
