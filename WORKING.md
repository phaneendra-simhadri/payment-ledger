# Developer guide

How to run, test and change the project without Docker. For the one-command setup, see the
[README](README.md).

## Requirements

- Python 3.12+
- PostgreSQL 14+ (16 recommended)
- Node.js 20+ (for the frontend)
- Redis (optional: without it, rate limits are kept in memory)

## 1. Backend

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
Copy-Item .env.example .env           # then edit DATABASE_URL and the secrets
```

Create the database (for example `createdb payment_ledger`), then apply the schema:

```powershell
alembic upgrade head
```

Run the three processes, each in its own terminal:

```powershell
uvicorn app.main:app --reload                 # API on :8000, docs at /docs
python -m app.workers.main                    # webhooks, the simulated bank (payouts), reconciliation
python -m scripts.webhook_receiver            # example receiver on :9000 (matches WEBHOOK_URL in .env.example)
```

## 2. Frontend

```powershell
cd frontend
npm install
npm run dev                                   # http://localhost:5173 (proxies /api to :8000)
```

## 3. Tests

The tests need an empty PostgreSQL database that they are allowed to wipe:

```powershell
createdb payment_ledger_test
$env:TEST_DATABASE_URL = "postgresql+asyncpg://postgres:postgres@localhost:5432/payment_ledger_test"
pytest                                        # 121 tests, about a minute
pytest --cov                                  # with coverage
pytest tests/test_concurrency.py -v           # just the concurrency proofs
pytest tests/test_randomized.py -v            # random concurrent workloads checked against a model
ruff check .                                  # lint
```

The test suite builds the schema with the real migrations (downgrade to base, then upgrade to
head), so it tests the migrations too.

## 4. End-to-end and load testing

```powershell
python -m scripts.smoke_test http://localhost:8000    # walks the whole system; needs ADMIN_API_KEY=local-admin-key
                                                      # (on :8080, through nginx, it also tests the login limit)
$env:RATE_LIMIT_ENABLED = "false"; uvicorn app.main:app --workers 4
locust -f locustfile.py --host http://localhost:8000 --headless -u 100 -r 20 -t 60s
```

## 5. Changing the schema

Never edit a migration that has already run anywhere. Create a new one:

```powershell
alembic revision -m "add holds table"
```

Write `upgrade()` and `downgrade()` by hand, then run `alembic upgrade head`. If the change
touches money, add a constraint for it in the database, not only a check in Python.

## 6. Where to start reading

1. [app/services/ledger.py](app/services/ledger.py): the posting engine. Its docstring is the whole design in one page.
2. [alembic/versions/0001_initial_schema.py](alembic/versions/0001_initial_schema.py): the rules the database enforces.
3. [tests/test_concurrency.py](tests/test_concurrency.py) and [tests/test_idempotency.py](tests/test_idempotency.py): the proofs.
4. [app/services/payouts.py](app/services/payouts.py) and [alembic/versions/0002_payouts_running_balances.py](alembic/versions/0002_payouts_running_balances.py): payouts, `seq` and running balances.
5. [tests/test_payouts.py](tests/test_payouts.py) and [tests/test_randomized.py](tests/test_randomized.py): forced races and the model-based test.
6. [app/workers/webhook_tasks.py](app/workers/webhook_tasks.py): outbox delivery.
7. [app/jobs/reconciliation.py](app/jobs/reconciliation.py): the six audit queries.
8. [docs/DESIGN.md](docs/DESIGN.md): the reasoning, diagrams, trade-offs and interview questions.

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| `relation "accounts" does not exist` | Run `alembic upgrade head` against the same `DATABASE_URL` the app uses. |
| `No system_bank account for INR` (or `payout_clearing`) | Same cause: the migrations seed the system accounts. |
| Withdrawals stay "On its way" | The worker is not running, or `SIMULATED_BANK_ENABLED=false`. Payouts are answered by the worker after `PAYOUT_SETTLEMENT_DELAY_SECONDS`. |
| `503 TRY_AGAIN` | A request waited longer than `DB_LOCK_TIMEOUT_MS` for a wallet lock. Retry with the same `Idempotency-Key`. Frequent 503s mean something holds locks too long: look for long transactions in `pg_stat_activity`. |
| Tests fail during setup with a foreign key error | Fixed automatically now (leftovers are wiped at session start); if it persists, drop and recreate the test database. |
| Production start fails with a `JWT_SECRET` error | Intended: set long random secrets in production. |
| Frontend shows "Could not reach the server" | Is the API running on :8000? The Vite proxy forwards `/api` there. |
| `/ready` reports `redis: degraded` | Redis is unreachable. Rate limiting is failing open, and everything else works. |
