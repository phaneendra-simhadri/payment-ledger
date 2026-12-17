"""End-to-end smoke test against a running stack (for example `docker compose up`).

    python -m scripts.smoke_test [base_url]        (default http://localhost:8080)

It walks through the whole system the way a user and an operator would: sign up, add money,
pay someone, retry the payment, check balances, confirm the worker delivered the webhooks,
and run reconciliation. It exits non-zero on the first thing that is wrong.
"""

from __future__ import annotations

import os
import sys
import time
import uuid

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else 'http://localhost:8080').rstrip('/')
API = f'{BASE}/api/v1'
ADMIN = {'X-Admin-Key': os.environ.get('ADMIN_API_KEY', 'local-admin-key')}


def check(condition: bool, message: str) -> None:
    if not condition:
        print(f'FAIL: {message}')
        sys.exit(1)
    print(f'ok    {message}')


def wait_until_up(client: httpx.Client, timeout: float = 120) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if client.get(f'{API}/auth/me').status_code == 401:
                return
        except httpx.HTTPError:
            pass
        time.sleep(2)
    check(False, f'stack did not come up at {BASE} within {timeout:.0f}s')


def signup(client: httpx.Client, name: str) -> tuple[dict[str, str], str, str]:
    email = f'{name.lower()}-{uuid.uuid4().hex[:6]}@example.com'
    password = 'smoke-test-password'  # noqa: S105 (throwaway test account)
    check(client.post(f'{API}/auth/register', json={'email': email, 'name': name, 'password': password}).status_code == 201,
          f'register {name}')
    token = client.post(f'{API}/auth/login', json={'email': email, 'password': password}).json()['access_token']
    headers = {'Authorization': f'Bearer {token}'}
    wallet = client.get(f'{API}/accounts', headers=headers).json()[0]['account_id']
    return headers, wallet, email


def main() -> None:
    with httpx.Client(timeout=10) as client:
        wait_until_up(client)
        alice, alice_wallet, _ = signup(client, 'Alice')
        bob, bob_wallet, bob_email = signup(client, 'Bob')

        topup = client.post(f'{API}/deposits', headers={**alice, 'Idempotency-Key': str(uuid.uuid4())},
                            json={'account_id': alice_wallet, 'amount': '500.00', 'currency': 'INR'})
        check(topup.status_code == 201, 'deposit 500.00 into Alice')

        recipient = client.get(f'{API}/recipients', params={'email': bob_email}, headers=alice).json()
        check(recipient['account_id'] == bob_wallet, 'look up Bob by email')

        key = str(uuid.uuid4())
        body = {'from_account_id': alice_wallet, 'to_account_id': bob_wallet, 'amount': '120.50', 'currency': 'INR'}
        first = client.post(f'{API}/transfers', headers={**alice, 'Idempotency-Key': key}, json=body)
        retry = client.post(f'{API}/transfers', headers={**alice, 'Idempotency-Key': key}, json=body)
        check(first.status_code == 201, 'transfer 120.50 to Bob')
        check(retry.headers.get('Idempotent-Replayed') == 'true', 'retry with the same key is a replay')

        alice_balance = client.get(f'{API}/accounts/{alice_wallet}', headers=alice).json()['balance']
        bob_balance = client.get(f'{API}/accounts/{bob_wallet}', headers=bob).json()['balance']
        check((alice_balance, bob_balance) == ('379.50', '120.50'),
              f'balances are 379.50 / 120.50 (got {alice_balance} / {bob_balance})')

        overdraft = client.post(f'{API}/transfers', headers={**bob, 'Idempotency-Key': str(uuid.uuid4())},
                                json={**body, 'from_account_id': bob_wallet, 'to_account_id': alice_wallet, 'amount': '9999.00'})
        check(overdraft.json().get('error') == 'INSUFFICIENT_FUNDS', 'overdraft is refused')

        deadline = time.monotonic() + 30
        delivered: list = []
        while time.monotonic() < deadline:
            delivered = client.get(f'{API}/admin/webhooks', params={'status': 'delivered'}, headers=ADMIN).json()
            if {first.json()['transaction_id'], topup.json()['transaction_id']} <= {e['transaction_id'] for e in delivered}:
                break
            time.sleep(1)
        check(len(delivered) >= 2, 'worker delivered the signed webhooks')

        report = client.post(f'{API}/admin/reconciliations', headers=ADMIN).json()
        check(report['status'] == 'ok' and report['details']['global_net'] == '0.00', 'reconciliation is clean')
    print('\nAll smoke checks passed.')


if __name__ == '__main__':
    main()
