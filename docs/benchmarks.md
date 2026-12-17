# Benchmarks

Measured on 2026-12-17 with [locustfile.py](../locustfile.py), on the version with payouts,
running balances and lock timeouts.

## Setup

Everything ran on one laptop, so the API, the worker, the database and the load generator
competed for the same CPU. Treat the numbers as a lower bound, not a capacity plan.

| | |
|---|---|
| Machine | AMD Ryzen 7 7840HS (8 cores / 16 threads), 16 GB RAM, Windows 11 |
| Database | PostgreSQL 16.2, default configuration, same machine, fresh database |
| API | `uvicorn app.main:app --workers 4`, rate limiting off, access log off |
| Worker | one process: webhook delivery, plus the simulated bank answering payouts after 2 s |
| Webhooks | on: every money movement also writes an outbox row, delivered to a local receiver |
| Workload | each simulated user funds a wallet, then: 6 transfers to random other users : 1 transfer + idempotent retry : 1 withdrawal : 3 balance reads : 1 history page |

## 100 concurrent users, 60 s

| Endpoint | Requests | Failures | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|
| `POST /transfers` | 9,758 | 0 | 20 ms | 61 ms | 130 ms |
| `POST /transfers` (idempotent replay) | 1,400 | 0 | 12 ms | 36 ms | 64 ms |
| `POST /withdrawals` | 1,393 | 0 | 23 ms | 66 ms | 160 ms |
| `GET /accounts/{id}` | 4,221 | 0 | 9 ms | 28 ms | 77 ms |
| `GET /accounts/{id}/transactions` | 1,322 | 0 | 16 ms | 42 ms | 110 ms |
| **All requests** | **18,494** | **0** | 17 ms | 61 ms | 330 ms |

About **165 transfers/s** and 310 requests/s overall. The all-requests p99 is dominated by
sign-up and login, which are deliberately slow (bcrypt, cost 12, about 250 ms of CPU per hash,
and 2.5 s while 100 users register at once). At this load the limit was the load generator's
think time, not the server.

Compared with the version before payouts (p50 18 ms, p99 110 ms for transfers), the extra work
per transfer (one `SET LOCAL lock_timeout` round trip, the running balance, the identity
sequence) costs about 2 ms at the median.

### Integrity afterwards

| Check | Result |
|---|---|
| Transactions | 12,752 (transfers, withdrawals, and 1,405 payout settlements and returns) |
| Ledger entries | 25,504: exactly 2 per transaction |
| Outbox events | 12,752: exactly 1 per transaction |
| Payouts | 1,383 settled, 22 returned by the simulated bank, 0 left pending |
| Reconciliation (all six checks, including running balances and payout clearing) | ok, 0 mismatches, global sum 0.00, 75 ms |
| Duplicate idempotency keys | 0 |
| Deadlocks in the PostgreSQL log during the run | 0 |

The database counts are slightly higher than Locust's request counts: when the test stops,
requests already in flight still commit on the server, but Locust no longer counts them.

## 400 concurrent users, 90 s (overload, previous version)

| | |
|---|---|
| Throughput | ~470 requests/s overall, ~260 transfers/s: this is where this laptop saturates |
| Transfer latency | p50 400 ms, p99 1.8 s: requests queue up, as expected past saturation |
| Failures | **0 of 42,038** |
| Integrity afterwards | 34,826 transactions, 0 reconciliation mismatches, 0 duplicates, 0 deadlocks |

## Migration and reconciliation on a larger ledger

A database with 1,000 wallets and 100,000 transactions (200,000 entries) was built in the old
(0001) schema, then migrated:

| | |
|---|---|
| `alembic upgrade head` (0001 → 0002: number every entry in time order, backfill running balances) | ≈ 10 s, in one transaction |
| Entries numbered in time order | all 200,000 |
| Reconciliation afterwards (6 checks over 100,000 transactions) | ok, 857 ms |

During those 10 s the backfill blocks writes to `ledger_entries`. That is acceptable here; on a
production-sized table the backfill would run online in batches (see DESIGN.md §14).

## Reproduce

```bash
RATE_LIMIT_ENABLED=false uvicorn app.main:app --workers 4 --no-access-log
PAYOUT_SETTLEMENT_DELAY_SECONDS=2 python -m app.workers.main
python -m scripts.webhook_receiver
locust -f locustfile.py --host http://localhost:8000 --headless -u 100 -r 20 -t 60s
curl -X POST -H "X-Admin-Key: $ADMIN_API_KEY" localhost:8000/api/v1/admin/reconciliations
```
