"""Small helpers that drive the API the way a real client would."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

import httpx
from sqlalchemy import text

from app.database import SessionLocal
from app.services import balance as services_balance

API = '/api/v1'


@dataclass
class TestUser:
    __test__ = False  # not a test class, despite the name

    email: str
    name: str
    headers: dict[str, str]
    wallet_id: str


async def register(client: httpx.AsyncClient, name: str = 'Alice') -> TestUser:
    email = f'{name.lower()}-{uuid.uuid4().hex[:8]}@example.com'
    password = 'correct horse battery'
    response = await client.post(f'{API}/auth/register', json={'email': email, 'name': name, 'password': password})
    assert response.status_code == 201, response.text
    login = await client.post(f'{API}/auth/login', json={'email': email, 'password': password})
    assert login.status_code == 200, login.text
    headers = {'Authorization': f"Bearer {login.json()['access_token']}"}
    wallets = await client.get(f'{API}/accounts', headers=headers)
    return TestUser(email=email, name=name, headers=headers, wallet_id=wallets.json()[0]['account_id'])


def with_key(user: TestUser, key: str | None = None) -> dict[str, str]:
    return {**user.headers, 'Idempotency-Key': key or str(uuid.uuid4())}


async def deposit(client: httpx.AsyncClient, user: TestUser, amount: str, key: str | None = None) -> httpx.Response:
    return await client.post(
        f'{API}/deposits', headers=with_key(user, key),
        json={'account_id': user.wallet_id, 'amount': amount, 'currency': 'INR'},
    )


async def withdraw(client: httpx.AsyncClient, user: TestUser, amount: str, key: str | None = None) -> httpx.Response:
    return await client.post(
        f'{API}/withdrawals', headers=with_key(user, key),
        json={'account_id': user.wallet_id, 'amount': amount, 'currency': 'INR'},
    )


async def transfer(
    client: httpx.AsyncClient, sender: TestUser, recipient_wallet: str, amount: str,
    key: str | None = None, currency: str = 'INR', description: str | None = None,
) -> httpx.Response:
    body = {'from_account_id': sender.wallet_id, 'to_account_id': recipient_wallet, 'amount': amount, 'currency': currency}
    if description is not None:
        body['description'] = description
    return await client.post(f'{API}/transfers', headers=with_key(sender, key), json=body)


async def balance(client: httpx.AsyncClient, user: TestUser) -> Decimal:
    response = await client.get(f'{API}/accounts/{user.wallet_id}', headers=user.headers)
    assert response.status_code == 200, response.text
    return Decimal(response.json()['balance'])


async def funded_user(client: httpx.AsyncClient, name: str, amount: str) -> TestUser:
    user = await register(client, name)
    assert (await deposit(client, user, amount)).status_code == 201
    return user


async def ledger_balance(wallet_id: str) -> Decimal:
    """Recompute a balance from the ledger entries, ignoring the cached column."""
    async with SessionLocal() as session:
        return await services_balance.ledger_balance(session, uuid.UUID(wallet_id))


async def count(table: str) -> int:
    async with SessionLocal() as session:
        return await session.scalar(text(f'SELECT COUNT(*) FROM {table}'))  # noqa: S608 (test-only, fixed names)


ADMIN = {'X-Admin-Key': 'test-admin-key'}


async def settle(client: httpx.AsyncClient, payout_id: str) -> httpx.Response:
    return await client.post(f'{API}/admin/payouts/{payout_id}/settle', headers=ADMIN)


async def fail(client: httpx.AsyncClient, payout_id: str, reason: str = 'Account closed') -> httpx.Response:
    return await client.post(f'{API}/admin/payouts/{payout_id}/fail', headers=ADMIN, json={'reason': reason})


async def system_balance(account_type: str, currency: str = 'INR') -> Decimal:
    """Ledger balance of a system account (system_bank or payout_clearing)."""
    async with SessionLocal() as session:
        account_id = await session.scalar(
            text('SELECT id FROM accounts WHERE account_type = :type AND currency = :currency'),
            {'type': account_type, 'currency': currency},
        )
        return await services_balance.ledger_balance(session, account_id)
