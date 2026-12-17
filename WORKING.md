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
python -m app.workers.main                    # webhook delivery + scheduled reconciliation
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
pytest                                        # 89 tests, about 20 s
pytest --cov                                  # with coverage
pytest tests/test_concurrency.py -v           # just the concurrency proofs
ruff check .                                  # lint
```

The test suite builds the schema with the real migrations (downgrade to base, then upgrade to
head), so it tests the migrations too.

## 4. End-to-end and load testing

```powershell
python -m scripts.smoke_test http://localhost:8000    # walks the whole system; needs ADMIN_API_KEY=local-admin-key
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
4. [app/workers/webhook_tasks.py](app/workers/webhook_tasks.py): outbox delivery.
5. [docs/DESIGN.md](docs/DESIGN.md): the reasoning, trade-offs and interview questions.

## 7. Troubleshooting

| Symptom | Fix |
|---|---|
| `relation "accounts" does not exist` | Run `alembic upgrade head` against the same `DATABASE_URL` the app uses. |
| `No system bank account for INR` | Same cause: the migration seeds the system accounts. |
| Production start fails with a `JWT_SECRET` error | Intended: set long random secrets in production. |
| Frontend shows "Could not reach the server" | Is the API running on :8000? The Vite proxy forwards `/api` there. |
| `/ready` reports `redis: degraded` | Redis is unreachable. Rate limiting is failing open, and everything else works. |
