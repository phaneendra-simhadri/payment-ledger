# Payment Ledger

[![CI](https://github.com/phaneendra-simhadri/payment-ledger/actions/workflows/ci.yml/badge.svg)](https://github.com/phaneendra-simhadri/payment-ledger/actions/workflows/ci.yml)

A wallet and payments backend built on a **double-entry ledger**, where money moves exactly
once and is never lost, even under heavy concurrency, client retries, crashes and banks that
send money back.

**FastAPI · PostgreSQL · SQLAlchemy (async) · Redis · React · Docker · GitHub Actions**

```mermaid
flowchart LR
    C[client] -->|"POST + Idempotency-Key"| A[API]
    A -->|"one transaction: lock wallets in id order,<br/>2 entries, balances, outbox event"| DB[(PostgreSQL<br/>constraints + triggers)]
    W[worker] -->|"SKIP LOCKED + lease"| DB
    W -->|"signed webhooks, retries"| R[receiver]
    W -->|"simulated bank:<br/>settle or return payouts"| DB
    W -->|"reconciliation:<br/>6 independent checks"| DB
```

## What it guarantees, and how each guarantee is proven

| Guarantee | How | Proof |
|---|---|---|
| Money is never created or destroyed | Every movement is a debit and a credit of the same amount. A **deferred constraint trigger** rejects any transaction whose entries do not balance, at `COMMIT`. | [test_ledger_invariants.py](tests/test_ledger_invariants.py); reconciliation's global sum = 0 |
| No overdrafts, even with 100 simultaneous payments | Wallet rows are locked with `SELECT … FOR NO KEY UPDATE` before the funds check; a `CHECK (balance >= 0)` constraint backs it up. | 100 parallel transfers against a balance that covers 50 → exactly 50 succeed |
| No deadlocks | Locks are always taken in account-id order. | 200 parallel A→B / B→A transfers. With the ordering removed, PostgreSQL logged 195 deadlocks; with it, 0, including under load. |
| A retried request never pays twice | `Idempotency-Key`, `UNIQUE (user, key)`, a request fingerprint, and a second key check after the lock | [test_idempotency.py](tests/test_idempotency.py): 20 identical concurrent requests → 1 transaction |
| Withdrawals are only final when the bank says so | A withdrawal moves money to a **payout clearing** account and opens a `pending` payout; the bank's answer **settles** it or **returns** the money. Row-locked, idempotent state machine. | [test_payouts.py](tests/test_payouts.py): 20 racing settle/fail calls, forced to collide → resolved exactly once |
| History cannot be rewritten, and gaps are detectable | Triggers reject `UPDATE`/`DELETE`; every wallet entry carries its **running balance**, which reconciliation re-derives link by link | Tamper tests: reconciliation names the exact entry that was altered |
| An event exists if and only if the money moved | **Transactional outbox**: the event row is written in the same DB transaction as the payment | `test_every_money_movement_writes_one_outbox_event` |
| Events survive crashes and slow receivers | Worker claims events with `FOR UPDATE SKIP LOCKED` plus a lease, retries with exponential backoff, signs with HMAC | [test_webhooks.py](tests/test_webhooks.py) |
| A stuck transaction cannot freeze a wallet | `lock_timeout`, `statement_timeout` and `idle_in_transaction_session_timeout`; a timeout answers **503 + Retry-After**, safe to retry | [test_database_limits.py](tests/test_database_limits.py) |
| The whole system matches a simple model | Random concurrent workloads (transfers, double-clicks, withdrawals, duplicated bank callbacks) are compared with a dictionary of expected balances | [test_randomized.py](tests/test_randomized.py) |

**121 tests**, all against real PostgreSQL, because row locks, triggers, sequences and
`SKIP LOCKED` are exactly what is being tested. Every concurrency test was checked by breaking
the code on purpose (no wallet lock, no lock ordering, no second idempotency check, no payout
lock) and watching it fail. How each technique works: [DESIGN.md §13](docs/DESIGN.md#13-how-it-is-tested).

## Performance

One laptop (Ryzen 7 7840HS; PostgreSQL, worker and load generator on the same machine),
100 concurrent users for 60 s, with webhooks and payouts running:

| | Throughput | p50 | p95 | p99 | Errors |
|---|---:|---:|---:|---:|---:|
| `POST /transfers` | ~165/s | 20 ms | 61 ms | 130 ms | 0 |
| `POST /withdrawals` | ~24/s | 23 ms | 66 ms | 160 ms | 0 |
| All requests | ~310/s | 17 ms | 61 ms | 330 ms | 0 of 18,494 |

Afterwards: 12,752 transactions, 1,405 payouts all settled or returned, reconciliation clean in
75 ms. At 4× overload (400 users) there were still **0 errors in 42,038 requests**. Migrating a
200,000-entry ledger to the current schema takes ≈ 10 s. Details: [docs/benchmarks.md](docs/benchmarks.md).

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

In the app, withdraw any amount and watch it settle a few seconds later. Withdraw an amount
ending in **.13** (say 250.13) and the test bank returns it to your wallet.

Without Docker: [WORKING.md](WORKING.md).

## API

All endpoints are under `/api/v1`. Money endpoints require an `Idempotency-Key` header.
Amounts are strings with at most two decimals (`"125.50"`), never floats.

| Method | Path | |
|---|---|---|
| `POST` | `/auth/register` | Create a user and their INR wallet (rate limited per IP) |
| `POST` | `/auth/login` | Get a JWT (rate limited per IP and per account) |
| `GET` | `/auth/me` | Current user |
| `GET` `POST` | `/accounts` | List wallets / open a wallet in another currency |
| `GET` | `/accounts/{id}` | Wallet and balance |
| `GET` | `/accounts/{id}/transactions?limit=&cursor=` | Statement: entries newest first, with running balances and payout status; cursor-paginated |
| `GET` | `/recipients?email=` | Resolve a recipient's wallet and name before paying |
| `POST` | `/deposits` | Add money (simulated top-up): bank → wallet |
| `POST` | `/withdrawals` | Wallet → payout clearing; opens a `pending` payout |
| `GET` | `/payouts?status=` · `/payouts/{id}` | Your payouts and where each one is |
| `POST` | `/transfers` | Wallet → another user's wallet |
| `GET` | `/admin/payouts` · `POST /admin/payouts/{id}/settle` · `/fail` | What an operator does with the bank's report |
| `POST` | `/admin/reconciliations` | Run reconciliation |
| `GET` | `/admin/webhooks?status=dead` · `POST /admin/webhooks/{id}/retry` | Dead-letter handling |
| `GET` | `/health` · `/ready` · `/metrics` | Liveness, readiness, Prometheus |

Admin endpoints need the `X-Admin-Key` header.

```bash
curl -X POST localhost:8000/api/v1/withdrawals \
  -H "Authorization: Bearer $TOKEN" -H "Idempotency-Key: 6f1c…" -H "Content-Type: application/json" \
  -d '{"account_id":"…","amount":"250.00","currency":"INR"}'
```

```json
{
  "transaction_id": "d1824c85-…",
  "type": "withdrawal",
  "amount": "250.00",
  "currency": "INR",
  "description": null,
  "entries": [
    {"account_id": "wallet…",   "direction": "debit",  "amount": "250.00"},
    {"account_id": "clearing…", "direction": "credit", "amount": "250.00"}
  ],
  "created_at": "2026-12-17T11:28:19Z",
  "payout": {"payout_id": "9b0e…", "status": "pending", "resolution_transaction_id": null, "…": "…"}
}
```

Sending the same request again returns the same transaction (with the payout's current status)
and `Idempotent-Replayed: true`. Errors always look like
`{"error": "INSUFFICIENT_FUNDS", "message": "…", "request_id": "…"}`; a database timeout is
`503 TRY_AGAIN` with `Retry-After`.

## How it is built

```
app/
  services/ledger.py          the posting engine: idempotency → lock → validate → write → commit
  services/payouts.py         the payout state machine: settle or return, exactly once
  services/idempotency.py     keys, fingerprints, replay
  services/accounts.py        wallets, statements with keyset (cursor) pagination
  services/webhooks.py        outbox writes, HMAC signing and verification
  services/rate_limiter.py    fixed-window limits in Redis (in-memory fallback)
  jobs/reconciliation.py      six independent checks over one consistent snapshot
  workers/webhook_tasks.py    claim (SKIP LOCKED + lease) → deliver → record, with backoff
  workers/bank_simulator.py   stands in for the bank in development (never in production)
  workers/main.py             the worker process
  routers/                    thin HTTP layer
alembic/versions/             schema, constraints and triggers: the rules that live in the database
tests/                        121 tests against PostgreSQL, including randomized and migration tests
frontend/                     React wallet: statement with running balances, live payout status,
                              and a double-send demo
```

**Design decisions, trade-offs, diagrams and interview questions: [docs/DESIGN.md](docs/DESIGN.md).**
