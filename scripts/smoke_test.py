"""End-to-end smoke test against a running stack (for example `docker compose up`).

    python -m scripts.smoke_test [base_url]        (default http://localhost:8080)

It walks through the whole system the way a user and an operator would: sign up, add money,
pay someone, retry the payment, check balances, withdraw to the bank (one payout the simulated
bank settles, one it returns), page through history, confirm the worker delivered the webhooks,
run reconciliation, and check that a faked client address does not dodge the login limit. It
exits non-zero on the first thing that is wrong.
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


def post_when_allowed(client: httpx.Client, path: str, body: dict[str, str]) -> httpx.Response:
    """POST, waiting out a rate limit left over from a run that finished moments ago."""
    response = client.post(f'{API}{path}', json=body)
    if response.status_code == 429:
        seconds = int(response.headers['Retry-After'])
        print(f'...   rate limited by an earlier run, waiting {seconds}s')
        time.sleep(seconds + 1)
        response = client.post(f'{API}{path}', json=body)
    return response


def check_login_limit(client: httpx.Client) -> None:
    """Guess passwords while claiming to be a new client each time. The proxy must ignore the claim.

    The limit is 10 a minute, so of 21 quick guesses at least 11 share a window: one must get 429.
    Every guess uses a different email, so the per-account limit plays no part.
    """
    if 'nginx' not in client.get(BASE).headers.get('Server', ''):
        print('skip  login limit with a faked address: only meaningful through the nginx proxy')
        return
    for i in range(21):
        guess = client.post(f'{API}/auth/login', headers={'X-Forwarded-For': f'203.0.113.{i}'},
                            json={'email': f'nobody-{uuid.uuid4().hex[:8]}@example.com', 'password': 'a wrong guess'})
        if guess.status_code == 429:
            break
    check(guess.status_code == 429, 'a faked X-Forwarded-For does not dodge the login limit')


def signup(client: httpx.Client, name: str) -> tuple[dict[str, str], str, str]:
    email = f'{name.lower()}-{uuid.uuid4().hex[:6]}@example.com'
    password = 'smoke-test-password'  # noqa: S105 (throwaway test account)
    registered = post_when_allowed(client, '/auth/register', {'email': email, 'name': name, 'password': password})
    check(registered.status_code == 201, f'register {name}')
    token = post_when_allowed(client, '/auth/login', {'email': email, 'password': password}).json()['access_token']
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

        payout_ids = {}
        for amount in ('20.00', '10.13'):  # the simulated bank returns amounts ending in .13
            withdrawal = client.post(f'{API}/withdrawals', headers={**bob, 'Idempotency-Key': str(uuid.uuid4())},
                                     json={'account_id': bob_wallet, 'amount': amount, 'currency': 'INR'})
            check(withdrawal.status_code == 201 and withdrawal.json()['payout']['status'] == 'pending',
                  f'withdraw {amount}: payout pending')
            payout_ids[amount] = withdrawal.json()['payout']['payout_id']

        deadline = time.monotonic() + 60
        statuses: dict = {}
        while time.monotonic() < deadline:
            statuses = {p['payout_id']: p['status'] for p in client.get(f'{API}/payouts', headers=bob).json()}
            if 'pending' not in statuses.values():
                break
            time.sleep(1)
        check(statuses.get(payout_ids['20.00']) == 'settled', 'the bank settled the 20.00 payout')
        check(statuses.get(payout_ids['10.13']) == 'failed', 'the bank returned the 10.13 payout')
        bob_balance = client.get(f'{API}/accounts/{bob_wallet}', headers=bob).json()['balance']
        check(bob_balance == '100.50', f'returned money is back in the wallet (balance {bob_balance})')

        first_page = client.get(f'{API}/accounts/{bob_wallet}/transactions', params={'limit': 2}, headers=bob).json()
        second_page = client.get(f'{API}/accounts/{bob_wallet}/transactions',
                                 params={'limit': 2, 'cursor': first_page['next_cursor']}, headers=bob).json()
        check(first_page['items'][0]['type'] == 'payout_reversal' and first_page['items'][0]['balance_after'] == '100.50',
              'history shows the returned payout with its running balance')
        # Bob has 4 entries (transfer in, two withdrawals, one return): two full pages, then the end.
        first_ids = {item['transaction_id'] for item in first_page['items']}
        second_ids = {item['transaction_id'] for item in second_page['items']}
        check(len(second_ids) == 2 and second_page['next_cursor'] is None and first_ids.isdisjoint(second_ids),
              'history pages with a cursor, no entry twice')

        deadline = time.monotonic() + 30
        delivered: list = []
        while time.monotonic() < deadline:
            delivered = client.get(f'{API}/admin/webhooks', params={'status': 'delivered'}, headers=ADMIN).json()
            if {first.json()['transaction_id'], topup.json()['transaction_id']} <= {e['transaction_id'] for e in delivered}:
                break
            time.sleep(1)
        check(len(delivered) >= 2, 'worker delivered the signed webhooks')

        report = client.post(f'{API}/admin/reconciliations', headers=ADMIN).json()
        check(report['status'] == 'ok' and report['details']['global_net'] == '0.00',
              f"reconciliation is clean ({report['transactions_checked']} transactions)")

        check_login_limit(client)  # last, because it uses up this minute's logins
    print('\nAll smoke checks passed.')


if __name__ == '__main__':
    main()
