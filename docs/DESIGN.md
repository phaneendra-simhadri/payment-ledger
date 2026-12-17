# Design

This document explains **why** the system is built the way it is. Read it alongside
[app/services/ledger.py](../app/services/ledger.py) and the
[migration](../alembic/versions/0001_initial_schema.py).

## 1. The data model

```
users ──< accounts ──< ledger_entries >── transactions ──< webhook_deliveries
                                                               (the outbox)
```

| Table | What it holds |
|---|---|
| `accounts` | One row per wallet (`user_wallet`, owned by a user) or per platform account (`system_bank`, one per currency). `balance` is a cache, explained in §4. |
| `transactions` | The header of one money movement: type, amount, who started it, and the idempotency key. |
| `ledger_entries` | The movement itself: always exactly one **debit** (money leaves an account) and one **credit** (money arrives). |
| `webhook_deliveries` | Events waiting to be sent to an external system. |
| `reconciliation_logs` | The result of every audit run. |

### Double-entry and the sign convention

`balance(account) = Σ credits − Σ debits`, for every account, with no exceptions.

| Operation | Debit | Credit |
|---|---|---|
| Deposit ₹100 | system bank | Alice's wallet |
| Transfer ₹30 | Alice's wallet | Bob's wallet |
| Withdraw ₹20 | Bob's wallet | system bank |

After those three operations, Alice has 70, Bob has 10, and the bank has **−80**. The bank's
negative balance is exactly the money users currently hold on the platform. Add every account
together and the result is always **0**. That is the conservation invariant: money moves
between accounts but is never created or destroyed. The reconciliation job checks it.

Why not a single `balance` column updated with `+=`? A bare number cannot explain itself. With
a ledger, every rupee in every balance traces back to the entries that put it there. That is
what auditors and regulators require, and it is how you debug "where did this money come from?".

## 2. The rules the database enforces on its own

Application code has bugs. The rules that must never break are enforced by PostgreSQL itself,
so even a buggy deploy or a careless manual `UPDATE` cannot break them:

| Rule | Mechanism |
|---|---|
| Debits = credits for every transaction | `CONSTRAINT TRIGGER … DEFERRABLE INITIALLY DEFERRED`. "Deferred" means it runs at `COMMIT`, after both entries are inserted. A row-level check could not work, because after the first insert the transaction is always unbalanced. |
| Ledger is append-only | `BEFORE UPDATE OR DELETE` trigger that raises. Mistakes are fixed with a new, reversing transaction, never by editing history. |
| Wallets never go negative | `CHECK (account_type <> 'user_wallet' OR balance >= 0)` |
| One use per idempotency key per user | `UNIQUE (initiated_by, idempotency_key)` |
| One wallet per currency per user | `UNIQUE (owner_id, currency)` |

## 3. Posting a transaction, step by step

All of this is one database transaction in `_post()`:

```
1. idempotency fast path      SELECT the key. If found, replay it (or 409 if the request differs).
2. lock wallets in id order   SELECT … WHERE id IN (a, b) ORDER BY id FOR NO KEY UPDATE
3. idempotency check again    (see below for why this second check is needed)
4. validate                   owner? recipient exists? same currency? enough funds (read from the LOCKED row)?
5. write                      transaction + 2 entries + cached balances + outbox event
6. COMMIT                     deferred trigger checks balance; CHECK checks non-negative
```

### Why lock at all?

Without a lock, two requests can both read "balance = 100", both decide "60 is affordable",
and both write. The result is a balance of −20 (a *lost update*). `SELECT … FOR UPDATE` makes
the second request wait until the first commits, so it then reads the new balance of 40 and
refuses. `test_concurrent_transfers_never_overdraw` fires 100 transfers at once to prove this.

### Why lock in id order?

Transfer 1 (A→B) locks A, then wants B. Transfer 2 (B→A) locks B, then wants A. Each waits for
the other forever, which is a **deadlock**. PostgreSQL detects it after one second and kills
one of the transactions, and the user gets an error. If every transaction locks the lower id
first, both transfers try to lock the same row first: one waits, and no cycle is possible.
`ORDER BY id` in the locking query does this, because PostgreSQL locks rows in the order it
returns them.

### Why `FOR NO KEY UPDATE` instead of `FOR UPDATE`?

We only change `balance`, never the primary key. `FOR NO KEY UPDATE` is the lock an ordinary
`UPDATE` takes. Unlike `FOR UPDATE`, it does not block other transactions that only need to
*reference* the row through a foreign key (inserting a ledger entry checks that the account
exists). It is the narrowest lock that still serialises balance changes.

### Why check the idempotency key twice?

A user double-clicks "Pay ₹100" on a wallet holding exactly ₹100. Both requests carry key K.

- Without the second check: request 1 locks, pays and commits. Request 2 was waiting for the
  lock. Once it gets the lock it reads balance 0 and answers **"insufficient funds"**, even
  though the payment succeeded. The client sees an error for a payment that went through.
- With it: request 2 checks K again after it gets the lock, finds request 1's transaction, and
  returns it as a replay.

This is `test_concurrent_duplicates_that_spend_everything_all_get_the_original_result`. If the
same key is used concurrently on *different* wallets, the two requests do not share a lock. In
that case the `UNIQUE` constraint catches the second insert and it gets 409.

### Why are system accounts not locked?

Almost every deposit and withdrawal touches the bank account. Locking it would make every
deposit in the system wait in a single queue. This is the **hot account** problem. The bank
has no balance limit to protect, so it needs no lock, and its balance is computed from the
ledger instead of being cached.

## 4. The cached balance

Recomputing `SUM(entries)` on every payment gets slower as history grows. Instead,
`accounts.balance` is kept as a cache, and it is safe because:

1. it is updated in the **same transaction** as the entries, while the row is locked, so it can
   never disagree with a committed ledger;
2. the `CHECK` constraint applies to it;
3. reconciliation recomputes it from the entries and flags any drift. The test for this edits a
   balance by hand and watches reconciliation catch it.

The ledger stays the source of truth; the column is an index into it.

## 5. Idempotency

Networks fail *after* the server has done the work. The client cannot tell "payment failed"
from "payment succeeded but the response was lost". The only safe thing it can do is retry,
so retrying must be harmless.

- The client generates a key per **operation** (per press of "Send", not per HTTP attempt) and
  reuses it on every retry. The frontend's [useIdempotentAction](../frontend/src/hooks/useIdempotentAction.js)
  keeps the key only when the outcome is unknown (network error or 5xx), and drops it once the
  server has answered definitively.
- The server stores a SHA-256 **fingerprint** of the request with the key. Same key with a
  different body is a client bug and gets 409 instead of a silent replay. Amounts are
  normalised first, so `"50"` and `"50.00"` count as the same request.
- Keys are **scoped per user**. A global key would let user B guess user A's key and receive
  A's transaction in the response (a data leak), or block A's payment.
- Refused requests (insufficient funds) store nothing, because they moved no money. Retrying
  re-evaluates them, which is the useful behaviour after the user has topped up.
- Keys never expire, because they live on the transaction row. Stripe expires keys after 24
  hours to save storage; at this scale permanence is simpler and closes the window in which a
  late retry could pay twice.

## 6. Webhooks: the transactional outbox

The naive approach, "commit, then POST to the merchant", has two failure modes:

- the process crashes between commit and POST, and the event is **lost**;
- the POST runs first and then the commit fails, and you have announced a payment that **never
  happened**.

The outbox fixes both: the event row is inserted *in the same transaction* as the payment.
Either both commit or neither does. A separate worker delivers the events afterwards:

| Concern | Solution |
|---|---|
| Several workers must not send the same event | `UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED) RETURNING`. Each worker skips rows another worker has locked, so batches never overlap. |
| A worker crashes mid-delivery | Claiming a row pushes `next_attempt_at` 60 s into the future (a **lease**). If the worker dies, the lease expires and another worker picks the row up. |
| A crashed worker comes back late and overwrites a newer result | The outcome is only written `WHERE attempts = <the attempt it claimed>` |
| The receiver is down | Exponential backoff (10 s, 40 s, 160 s, … capped at 1 h). After 6 attempts the event is `dead` and shows up in `/admin/webhooks?status=dead` for a manual retry. |
| A slow receiver holds database resources | The HTTP call happens *outside* any database transaction |
| Forged or replayed events | `X-Ledger-Signature: t=…,v1=HMAC-SHA256(secret, "t.body")`, checked with a constant-time compare and a 5-minute tolerance |

Delivery is **at-least-once**: a lease can expire while a slow delivery is still in flight.
Exactly-once delivery over a network is not achievable. Receivers dedupe on the event id
(`X-Ledger-Event-Id`), as [scripts/webhook_receiver.py](../scripts/webhook_receiver.py) shows.

## 7. Reconciliation

It runs on a schedule in the worker, and on demand from the admin API. It is the auditor that
assumes nothing:

- unbalanced transactions (impossible given the trigger, and that is exactly why it is worth checking);
- wallets whose cached balance differs from the ledger, or whose ledger balance is negative;
- the global sum of all entries is 0.

It runs at `REPEATABLE READ`, so all its checks see one consistent snapshot while payments keep
committing. It also takes `pg_try_advisory_xact_lock`, so two workers never reconcile at the
same time.

## 8. Security

| Topic | Decision |
|---|---|
| Passwords | bcrypt (cost 12), run in a thread pool. Hashing takes about 250 ms of CPU and would otherwise block the async event loop. Passwords over bcrypt's 72-byte limit are refused, not silently truncated. |
| Login timing | A dummy hash is checked when the email does not exist, so response time does not reveal which emails are registered. |
| Tokens | Short-lived HS256 JWT (PyJWT). `exp` and `sub` are required, and `alg: none` is rejected. |
| Enumeration | Another user's wallet returns **404**, the same as a missing one, not 403 ("exists, but not yours"). |
| Brute force and abuse | Fixed-window rate limits in Redis: per user for mutations and reads, per IP for login. If Redis is down the limiter **fails open**, because a broken limiter should not take payments down. |
| Production config | The app refuses to start in production with default or short secrets. |
| Errors | Unexpected exceptions return a generic 500 with a `request_id`; the stack trace only goes to the logs. |
| Input | Amounts are strings validated by a regex, never floats. Unknown JSON fields are rejected. IDs are typed as UUIDs. |

## 9. Observability

- Every request gets an `X-Request-ID`, which appears on every log line (structlog, JSON in production) and in error bodies.
- Prometheus at `/metrics`: request latency by route template, transactions by type and outcome (created / replayed / rejected), webhook attempts by outcome, and reconciliation mismatches (alert when > 0).
- `/health` (is the process alive) and `/ready` (can it reach the database) are separate, so a database outage takes an instance out of the load balancer without the orchestrator restarting it in a loop.

## 10. Known limits, and what would change at scale

| Today | At larger scale |
|---|---|
| Deposits succeed instantly (simulated) | Deposits and withdrawals become `pending → settled / failed` state machines, driven by signed callbacks from the bank or card network, with **holds** that reserve funds while pending |
| Offset pagination | Keyset pagination on `(created_at, id)`, which stays fast at any depth |
| One PostgreSQL primary | Partition `ledger_entries` by time; shard by account id. The fixed lock order still prevents deadlocks within a shard. |
| A truly hot user wallet (a big merchant) serialises its payments on one row lock | Split it into N sub-accounts and spread credits across them |
| Outbox polled by the worker | Change data capture (Debezium) from the WAL into Kafka |
| Full-table reconciliation | Incremental reconciliation from a checkpoint, plus comparison against external bank statements |
| Access token only | Refresh tokens with rotation, and revocation |

## 11. Questions to be ready for

1. *Why not store just a balance?* See §1: auditability and traceability.
2. *Walk me through a transfer.* See §3, the six steps.
3. *What happens if two transfers hit the same wallet at once?* Row lock, so they run one after another; the second reads the updated balance.
4. *How do you prevent deadlocks?* Consistent lock order, plus a test that fails when it is removed.
5. *The client times out. What should it do?* Retry with the same idempotency key. See §5.
6. *Why check the key twice?* See §3: the double-click that spends the whole balance.
7. *Why not publish the webhook right after commit?* See §6: lost or phantom events.
8. *Can a webhook be delivered twice?* Yes, it is at-least-once, and receivers dedupe by event id.
9. *How do you know the balances are right?* The database constraints, plus independent reconciliation, plus a global sum of zero.
10. *What breaks first under load?* Hot accounts and bcrypt CPU. See §10 and [benchmarks.md](benchmarks.md).
11. *Why PostgreSQL rather than a NoSQL store?* Multi-row ACID transactions, row locks, constraints and deferred triggers are the whole design.
12. *Why is the bank account's balance negative?* See §1: it equals the money users hold on the platform.
