# Payment Ledger

A wallet and payments backend built on a **double-entry ledger**, where money can be moved
exactly once and never lost, even under heavy concurrency, client retries and crashes.

**FastAPI · PostgreSQL · SQLAlchemy (async) · Redis · React · Docker · GitHub Actions**

```
deposit / withdraw / transfer ──► one PostgreSQL transaction ──► 2 ledger entries + outbox event
                                       │                                  │
                         row locks in a fixed order                worker delivers signed
                         idempotency key (unique)                  webhooks, with retries
                         CHECK + deferred triggers                       │
                                       ▼                                  ▼
                         reconciliation re-derives every balance   receiver dedupes by event id
```

## What it guarantees, and how each guarantee is proven

| Guarantee | How | Proof |
|---|---|---|
| Money is never created or destroyed | Every movement is a debit and a credit of the same amount. A **deferred constraint trigger** rejects any transaction whose entries do not balance, at `COMMIT`. | [test_ledger_invariants.py](tests/test_ledger_invariants.py), reconciliation's global sum = 0 |
| No overdrafts, even with 100 simultaneous payments | Wallet rows are locked with `SELECT … FOR NO KEY UPDATE` before the funds check, and a `CHECK (balance >= 0)` constraint backs it up. | `test_concurrent_transfers_never_overdraw`: 100 parallel transfers against a balance that covers 50 → exactly 50 succeed |
| No deadlocks | Locks are always taken in account-id order. | `test_opposite_direction_transfers_do_not_deadlock`: 200 parallel A→B / B→A transfers. With the ordering removed, PostgreSQL logged 195 deadlocks and the test failed. With it: 0 deadlocks, including during the load tests. |
| A retried request never pays twice | `Idempotency-Key` header, `UNIQUE (user, key)`, request fingerprint, and a second key check after the lock is taken | [test_idempotency.py](tests/test_idempotency.py): 20 identical concurrent requests → 1 transaction |
| History cannot be rewritten | Triggers reject `UPDATE`/`DELETE` on `ledger_entries` and `transactions` | `test_ledger_entries_cannot_be_updated` |
| An event exists if and only if the payment committed | **Transactional outbox**: the event row is written in the same DB transaction as the payment | `test_every_money_movement_writes_one_outbox_event` |
| Events survive crashes and slow receivers | Worker claims events with `FOR UPDATE SKIP LOCKED` plus a lease, retries with exponential backoff, and signs with HMAC | [test_webhooks.py](tests/test_webhooks.py) |
| Cached balances can be trusted | An independent reconciliation job re-derives every balance from the ledger in one `REPEATABLE READ` snapshot | [test_reconciliation.py](tests/test_reconciliation.py) |

**89 tests**, all against real PostgreSQL, because row locks, triggers and `SKIP LOCKED` are
exactly what is being tested. Each concurrency test was also checked by breaking the code on
purpose (no lock, no lock ordering, no second idempotency check) and watching it fail.

## Performance

On one laptop (Ryzen 7 7840HS, with PostgreSQL and the load generator on the same machine), 100 concurrent users, 60 s:

| | Throughput | p50 | p95 | p99 | Errors |
|---|---:|---:|---:|---:|---:|
| `POST /transfers` | ~180/s | 18 ms | 48 ms | 110 ms | 0 |
| All requests | ~315/s | 15 ms | 47 ms | 280 ms | 0 of 18,791 |

At 4× overload (400 users) there were still **0 errors out of 42,038 requests**. Afterwards
reconciliation over 34,826 transactions found **0 mismatches** and a global sum of exactly 0.00.
Details: [docs/benchmarks.md](docs/benchmarks.md).

## Run it

**Everything with Docker** (PostgreSQL, Redis, migrations, API, worker, webhook receiver, frontend):

```bash
docker compose up --build
```

| | |
|---|---|
| App | http://localhost:8080 |
| API docs (OpenAPI) | http://localhost:8000/docs |
| Webhooks arriving | `docker compose logs -f webhook-receiver` |
| End-to-end check | `python -m scripts.smoke_test` |

Without Docker, see [WORKING.md](WORKING.md).

## API

All endpoints are under `/api/v1`. Money endpoints require an `Idempotency-Key` header.
Amounts are strings with at most two decimals (`"125.50"`), never floats.

| Method | Path | |
|---|---|---|
| `POST` | `/auth/register` | Create a user and their INR wallet |
| `POST` | `/auth/login` | Get a JWT (rate limited per IP) |
| `GET` | `/auth/me` | Current user |
| `GET` `POST` | `/accounts` | List wallets / open a wallet in another currency |
| `GET` | `/accounts/{id}` | Wallet and balance |
| `GET` | `/accounts/{id}/transactions` | Paginated history with counterparties |
| `GET` | `/recipients?email=` | Resolve a recipient's wallet and name before paying |
| `POST` | `/deposits` | Add money (simulated top-up): bank → wallet |
| `POST` | `/withdrawals` | Wallet → bank |
| `POST` | `/transfers` | Wallet → another user's wallet |
| `POST` | `/admin/reconciliations` | Run reconciliation (`X-Admin-Key`) |
| `GET` | `/admin/webhooks?status=dead` · `POST /admin/webhooks/{id}/retry` | Dead-letter handling |
| `GET` | `/health` · `/ready` · `/metrics` | Liveness, readiness, Prometheus |

```bash
curl -X POST localhost:8000/api/v1/transfers \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: 6f1c…" -H "Content-Type: application/json" \
  -d '{"from_account_id":"…","to_account_id":"…","amount":"50.00","currency":"INR","description":"Dinner"}'
```

```json
{
  "transaction_id": "d1824c85-…",
  "type": "transfer",
  "amount": "50.00",
  "currency": "INR",
  "description": "Dinner",
  "entries": [
    {"account_id": "sender…",    "direction": "debit",  "amount": "50.00"},
    {"account_id": "recipient…", "direction": "credit", "amount": "50.00"}
  ],
  "created_at": "2026-12-17T11:28:19Z"
}
```

Sending the same request again returns the same body with `Idempotent-Replayed: true`. Errors
always look like `{"error": "INSUFFICIENT_FUNDS", "message": "…", "request_id": "…"}`.

## How it is built

```
app/
  services/ledger.py         the posting engine: idempotency → lock → validate → write → commit
  services/idempotency.py    keys, fingerprints, replay
  services/webhooks.py       outbox writes, HMAC signing and verification
  services/rate_limiter.py   fixed-window limits in Redis (in-memory fallback)
  jobs/reconciliation.py     independent audit of the ledger
  workers/webhook_tasks.py   claim (SKIP LOCKED + lease) → deliver → record, with backoff
  workers/main.py            the worker process
  routers/                   thin HTTP layer
alembic/versions/            schema, constraints and triggers: the rules that live in the database
tests/                       89 tests against PostgreSQL
frontend/                    React wallet UI with a live double-send demo
```

Design decisions, trade-offs and what would change at larger scale: **[docs/DESIGN.md](docs/DESIGN.md)**.
