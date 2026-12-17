"""Load test:  locust -f locustfile.py --host http://localhost:8000

Each simulated user registers, funds their wallet, then keeps sending money to other simulated
users (picked at random, so wallets are locked by many requests at once), reading balances and
history, withdrawing to the bank (payouts that the worker's simulated bank settles while the
test runs), and occasionally retrying a payment with the same idempotency key.

Run the API with RATE_LIMIT_ENABLED=false, otherwise the per-user limits throttle the test.
Afterwards, POST /api/v1/admin/reconciliations to confirm the ledger is still consistent.
"""

from __future__ import annotations

import random
import uuid

from locust import HttpUser, between, task

PASSWORD = 'load-test-password'  # noqa: S105 (throwaway load-test accounts)
WALLETS: list[str] = []  # every simulated user's wallet, shared so transfers cross between users


class WalletUser(HttpUser):
    wait_time = between(0.1, 0.5)

    def on_start(self) -> None:
        email = f'load-{uuid.uuid4().hex}@example.com'
        self.client.post('/api/v1/auth/register', json={'email': email, 'name': 'Load User', 'password': PASSWORD})
        token = self.client.post('/api/v1/auth/login', json={'email': email, 'password': PASSWORD}).json()['access_token']
        self.auth = {'Authorization': f'Bearer {token}'}
        self.wallet = self.client.get('/api/v1/accounts', headers=self.auth).json()[0]['account_id']
        self.client.post(
            '/api/v1/deposits', headers=self._with_key(),
            json={'account_id': self.wallet, 'amount': '100000.00', 'currency': 'INR'},
        )
        WALLETS.append(self.wallet)

    def _with_key(self, key: str | None = None) -> dict[str, str]:
        return {**self.auth, 'Idempotency-Key': key or str(uuid.uuid4())}

    def _transfer_body(self) -> dict[str, str] | None:
        recipients = [wallet for wallet in WALLETS if wallet != self.wallet]
        if not recipients:
            return None
        return {
            'from_account_id': self.wallet,
            'to_account_id': random.choice(recipients),
            'amount': f'{random.randint(1, 50)}.{random.randint(0, 99):02d}',
            'currency': 'INR',
        }

    @task(6)
    def transfer(self) -> None:
        body = self._transfer_body()
        if body:
            self.client.post('/api/v1/transfers', headers=self._with_key(), json=body, name='POST /transfers')

    @task(1)
    def transfer_with_retry(self) -> None:
        """The same payment sent twice with one key: the second call must be a replay."""
        body = self._transfer_body()
        if not body:
            return
        headers = self._with_key()
        self.client.post('/api/v1/transfers', headers=headers, json=body, name='POST /transfers')
        with self.client.post(
            '/api/v1/transfers', headers=headers, json=body, name='POST /transfers (replay)', catch_response=True
        ) as response:
            if response.headers.get('Idempotent-Replayed') != 'true':
                response.failure('retry was not recognised as a replay')

    @task(1)
    def withdraw(self) -> None:
        self.client.post(
            '/api/v1/withdrawals', headers=self._with_key(), name='POST /withdrawals',
            json={'account_id': self.wallet, 'amount': f'{random.randint(1, 20)}.{random.randint(0, 99):02d}', 'currency': 'INR'},
        )

    @task(3)
    def balance(self) -> None:
        self.client.get(f'/api/v1/accounts/{self.wallet}', headers=self.auth, name='GET /accounts/{id}')

    @task(1)
    def history(self) -> None:
        self.client.get(f'/api/v1/accounts/{self.wallet}/transactions', headers=self.auth, name='GET /accounts/{id}/transactions')
