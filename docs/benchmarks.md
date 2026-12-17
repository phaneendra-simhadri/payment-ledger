# Benchmarks

Measured on 2026-12-17 with [locustfile.py](../locustfile.py).

## Setup

Everything ran on one laptop, so the API, the database and the load generator competed for
the same CPU. Treat the numbers as a lower bound, not a capacity plan.

| | |
|---|---|
| Machine | AMD Ryzen 7 7840HS (8 cores / 16 threads), 16 GB RAM, Windows 11 |
| Database | PostgreSQL 16.2, default configuration, same machine |
| API | `uvicorn app.main:app --workers 4`, rate limiting off, access log off |
| Webhooks | on (every money movement also writes an outbox row) |
| Workload | each simulated user funds a wallet, then sends money to random other users. Mix: 6 transfers : 1 transfer + idempotent retry : 3 balance reads : 1 history page |

## Results

### 100 concurrent users, 60 s (normal load)

| Endpoint | Requests | Failures | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|
| `POST /transfers` | 10,740 | 0 | 18 ms | 48 ms | 110 ms |
| `POST /transfers` (idempotent replay) | 1,560 | 0 | 10 ms | 27 ms | 41 ms |
| `GET /accounts/{id}` | 4,545 | 0 | 9 ms | 25 ms | 69 ms |
| `GET /accounts/{id}/transactions` | 1,546 | 0 | 15 ms | 36 ms | 100 ms |
| **All requests** | **18,791** | **0** | | | |

About **180 transfers/s** (315 requests/s overall). At this load the limit was the load
generator's think time, not the server.

### 400 concurrent users, 90 s (overload)

| | |
|---|---|
| Throughput | ~470 requests/s overall, ~260 transfers/s (this is where this laptop saturates) |
| Transfer latency | p50 400 ms, p99 1.8 s: requests queue up, as expected past saturation |
| Failures | **0 of 42,038** |

Login and registration are deliberately slow (bcrypt, cost 12, about 250 ms of CPU per hash)
and are excluded from the throughput figures.

## Integrity after both runs

After both runs, about 61,000 requests in total, the reconciliation job reported:

| Check | Result |
|---|---|
| Transactions | 34,826 |
| Ledger entries | 69,652 (exactly 2 per transaction) |
| Outbox events | 34,826 (exactly 1 per transaction) |
| Unbalanced transactions | 0 |
| Wallets whose cached balance differs from the ledger | 0 |
| Sum of all entries (money created or destroyed) | 0.00 |
| Duplicate transactions from retried requests | 0 |
| Deadlocks in the PostgreSQL log | 0 |
| Reconciliation time | 133 ms |

## Reproduce

```bash
RATE_LIMIT_ENABLED=false uvicorn app.main:app --workers 4 --no-access-log
locust -f locustfile.py --host http://localhost:8000 --headless -u 100 -r 20 -t 60s
curl -X POST -H "X-Admin-Key: $ADMIN_API_KEY" localhost:8000/api/v1/admin/reconciliations
```
