# Design

This document explains **why** the system is built the way it is. Read it next to
[app/services/ledger.py](../app/services/ledger.py), [app/services/payouts.py](../app/services/payouts.py)
and the migrations in [alembic/versions](../alembic/versions).

Contents:
[1 Data model](#1-the-data-model) ·
[2 Database rules](#2-the-rules-the-database-enforces-on-its-own) ·
[3 Posting](#3-posting-a-transaction-step-by-step) ·
[4 Balances](#4-cached-balances-and-running-balances) ·
[5 Idempotency](#5-idempotency) ·
[6 Payouts](#6-payouts-money-that-takes-time-to-leave) ·
[7 Webhooks](#7-webhooks-the-transactional-outbox) ·
[8 Reconciliation](#8-reconciliation) ·
[9 Pagination](#9-history-pagination) ·
[10 Timeouts](#10-timeouts-and-failure-handling) ·
[11 Security](#11-security) ·
[12 Observability](#12-observability) ·
[13 Testing](#13-how-it-is-tested) ·
[14 Limits](#14-known-limits-and-what-would-change-at-scale) ·
[15 Interview questions](#15-questions-to-be-ready-for)

## 1. The data model

```mermaid
erDiagram
    users ||--o{ accounts : owns
    users ||--o{ transactions : initiates
    users ||--o{ payouts : requests
    accounts ||--o{ ledger_entries : "is changed by"
    transactions ||--|{ ledger_entries : "has exactly 2"
    transactions ||--o{ webhook_deliveries : "announced by"
    payouts }o--|| transactions : "opened by (withdrawal)"
    payouts }o--o| transactions : "closed by (settlement / reversal)"

    accounts {
        uuid id PK
        uuid owner_id FK "NULL for system accounts"
        string account_type "user_wallet | system_bank | payout_clearing"
        string currency
        numeric balance "cache, wallets only"
    }
    transactions {
        uuid id PK
        uuid initiated_by FK
        string idempotency_key "UNIQUE per user"
        string request_hash
        string type
        numeric amount
    }
    ledger_entries {
        uuid id PK
        bigint seq "UNIQUE, ever increasing"
        uuid transaction_id FK
        uuid account_id FK
        string direction "debit | credit"
        numeric amount
        numeric balance_after "wallets only"
    }
    payouts {
        uuid id PK
        string status "pending | settled | failed"
        numeric amount
    }
```

| Table | What it holds |
|---|---|
| `accounts` | One row per wallet (`user_wallet`, owned by a user) or per platform account: `system_bank` and `payout_clearing`, one of each per currency. |
| `transactions` | The header of one money movement: type, amount, who started it, its idempotency key. Append-only. |
| `ledger_entries` | The movement itself: always one **debit** (money leaves an account) and one **credit** (money arrives). Append-only. |
| `payouts` | The lifecycle of a withdrawal (§6). The only mutable money table, and its status is tied to the ledger by constraints. |
| `webhook_deliveries` | The outbox: events waiting to be sent (§7). |
| `reconciliation_logs` | The result of every audit run (§8). |

### Double-entry and the sign convention

`balance(account) = Σ credits − Σ debits`, for every account, with no exceptions.

| Operation | Debit (money leaves) | Credit (money arrives) |
|---|---|---|
| Deposit ₹100 | `system_bank` | Alice's wallet |
| Transfer ₹30 to Bob | Alice's wallet | Bob's wallet |
| Withdraw ₹20 | Bob's wallet | `payout_clearing` |
| …the bank settles it | `payout_clearing` | `system_bank` |
| …or the bank returns it | `payout_clearing` | Bob's wallet |

After a deposit of 100, a transfer of 30 and a settled withdrawal of 20: Alice has 70, Bob 10,
clearing 0, and the bank **−80**. The bank's negative balance is exactly the money users hold on
the platform, and the sum over all accounts is always **0**. Money moves between accounts; it is
never created or destroyed. That is the conservation invariant, and reconciliation checks it.

Why not one `balance` column updated with `+=`? A bare number cannot explain itself. With a
ledger, every rupee in every balance traces back to the entries that put it there. That is what
auditors and regulators require, and it is how you answer "where did this money come from?".

## 2. The rules the database enforces on its own

Application code has bugs. The rules that must never break are enforced by PostgreSQL itself,
so a buggy deploy or a careless manual `UPDATE` cannot break them:

| Rule | Mechanism |
|---|---|
| Debits = credits for every transaction | `CONSTRAINT TRIGGER … DEFERRABLE INITIALLY DEFERRED`. "Deferred" means it runs at `COMMIT`, after both entries exist. A row-level check could not work: after the first insert the transaction is always unbalanced. |
| History is append-only | A `BEFORE UPDATE OR DELETE` trigger raises on `ledger_entries` and `transactions`. Mistakes are fixed with a new, reversing transaction, never by editing history. |
| Wallets never go negative | `CHECK (account_type <> 'user_wallet' OR balance >= 0)` |
| One use per idempotency key per user | `UNIQUE (initiated_by, idempotency_key)` |
| One wallet per currency per user; one system account of each kind per currency | `UNIQUE (owner_id, currency)` and a partial unique index on `(account_type, currency) WHERE owner_id IS NULL` |
| A payout's status agrees with the ledger | `CHECK ((status = 'pending') = (resolution_transaction_id IS NULL))`, plus the same for `resolved_at`, and only failures carry a reason. Each transaction can open or close at most one payout (`UNIQUE`). |
| Entry order is total and permanent | `seq BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE`: the application cannot even choose a value. |

## 3. Posting a transaction, step by step

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as API (_post)
    participant P as PostgreSQL
    C->>A: POST /transfers + Idempotency-Key K
    A->>P: SELECT transaction WHERE user = u AND key = K
    P-->>A: none (a hit would be replayed here)
    A->>P: SET LOCAL lock_timeout = 3s
    A->>P: SELECT wallets WHERE id IN (a, b) ORDER BY id FOR NO KEY UPDATE
    Note over P: waits while another transaction holds a or b
    A->>P: SELECT key K again (it may have committed while we waited)
    A->>A: validate owner, recipient, currency, funds (from the locked rows)
    A->>P: INSERT transaction, 2 entries (with balance_after), outbox event, UPDATE balances
    A->>P: COMMIT
    Note over P: deferred trigger: debits = credits · CHECK: no negative wallet
    A-->>C: 201 + Idempotent-Replayed: false
```

### Why lock at all?

Without a lock, two requests can both read "balance = 100", both decide 60 is affordable, and
both write. The result is −20: a **lost update**. `SELECT … FOR UPDATE` makes the second request
wait until the first commits; it then reads 40 and refuses. `test_concurrent_transfers_never_overdraw`
fires 100 transfers at once to prove it, and the randomized test (§13) loses hundreds of rupees
when the lock is removed.

### Why lock in id order?

Transfer 1 (A→B) locks A, then wants B. Transfer 2 (B→A) locks B, then wants A. Each waits for
the other forever: a **deadlock**. PostgreSQL detects it after a second and kills one of them.
If every transaction locks the lower id first, both go for the same row first; one waits, and no
cycle can form. `ORDER BY id` does this, because PostgreSQL locks rows in the order it returns
them. Removing it produced 195 deadlocks in the test log; with it there are none.

### Why `FOR NO KEY UPDATE` instead of `FOR UPDATE`?

We change `balance`, never the primary key. `FOR NO KEY UPDATE` is the lock an ordinary `UPDATE`
takes. Unlike `FOR UPDATE`, it does not block transactions that only need to *reference* the row
through a foreign key (inserting an entry or a payout checks that the account exists with a
`KEY SHARE` lock). It is the narrowest lock that still serialises balance changes.

### Why check the idempotency key twice?

A user double-clicks "Pay ₹100" on a wallet holding exactly ₹100. Both requests carry key K.

- Without the second check: request 1 locks, pays and commits. Request 2 was waiting for the
  lock; it then reads balance 0 and answers **"insufficient funds"**, though the payment went
  through. The client is told a successful payment failed.
- With it: request 2 checks K after getting the lock, finds request 1's transaction, and replays it.

If the same key is used concurrently on *different* wallets, the requests do not share a lock;
then the `UNIQUE` constraint catches the second insert, and it is replayed or refused with 409.

### Why are system accounts never locked?

Almost every deposit touches the bank account and every withdrawal the clearing account.
Locking them would put all deposits in the system into a single queue: the **hot account**
problem. They have no balance limit to protect, so they need no lock, and their balance is
computed from the ledger instead of cached.

## 4. Cached balances and running balances

**The cached balance.** Recomputing `SUM(entries)` on every payment gets slower as history grows,
so `accounts.balance` caches it. That is safe because it is updated in the same transaction as
the entries while the row is locked, the `CHECK` constraint applies to it, and reconciliation
recomputes it independently. The ledger stays the source of truth; the column is an index into it.

**The running balance.** Each wallet entry also stores `balance_after`, the balance right after
it, as on a bank statement. It is cheap: we hold the lock and already know the new balance. It
lets a user read their statement without arithmetic, and it lets reconciliation verify the whole
**chain**: entry *n*'s `balance_after` must equal entry *n−1*'s plus entry *n*'s amount. A wrong
total says "something is off"; a broken chain says *which entry*.

**Ordering entries: why `seq` and not `created_at`.** `created_at` is when a transaction
*started*. Transaction T1 can start first, wait for a lock, and commit after T2, so ordering by
time would put T1's entry before T2's while its balance was computed after. `seq` comes from a
sequence at `INSERT` time, and a wallet's entries are only ever inserted while its row is locked,
so for each wallet `seq` order is exactly the order its balance changed. It is also unique, which
makes it a perfect pagination cursor (§9).

System accounts get no running balance: they are never locked, so "the balance after this entry"
would not be well defined under concurrency.

## 5. Idempotency

Networks fail *after* the server has done the work. The client cannot tell "payment failed" from
"payment succeeded but the response was lost". The only safe move is to retry, so retrying must
be harmless.

- The client generates a key per **operation** (per press of "Send", not per HTTP attempt) and
  reuses it on every retry. The frontend's [useIdempotentAction](../frontend/src/hooks/useIdempotentAction.js)
  keeps the key only when the outcome is unknown (network error or 5xx) and drops it once the
  server has answered definitively.
- The server stores a SHA-256 **fingerprint** of the request with the key. Same key, different
  body is a client bug and gets 409, not a silent replay. Amounts are normalised first, so `"50"`
  and `"50.00"` are the same request.
- Keys are **scoped per user**. A global key would let user B guess user A's key and receive A's
  transaction in the response, or block A's payment.
- **Refusals store nothing.** "Insufficient funds" moved no money, so retrying re-evaluates.
  Consequence, found by the randomized test: two attempts with one key can get *refused, then
  accepted* if money arrived in between. The reverse never happens: once one attempt succeeds,
  every other attempt finds its key. (Stripe instead stores declines too. Both are defensible;
  re-evaluating is friendlier after a top-up.)
- **System keys cannot be squatted.** Payout settlements use keys like `sys/payout/<id>/settle`.
  The `Idempotency-Key` header only allows `[A-Za-z0-9_.:-]`, so no client can take such a key
  first and block a settlement.
- Keys never expire: they live on the transaction row. Stripe expires keys after 24 hours to
  save storage; at this scale permanence is simpler and leaves no window for a late double payment.

## 6. Payouts: money that takes time to leave

A real withdrawal is not instant. The bank takes time, and it can *return* the payment (closed
account, wrong details). Treating a withdrawal as finished the moment it is requested would
announce money that might come back. So a withdrawal opens a **payout**:

```mermaid
stateDiagram-v2
    [*] --> pending: POST /withdrawals<br/>wallet → payout_clearing
    pending --> settled: bank confirms<br/>payout_clearing → system_bank
    pending --> failed: bank returns it<br/>payout_clearing → wallet
    settled --> [*]
    failed --> [*]
```

**Why a clearing account?** The money must leave the wallet immediately (or it could be spent
twice while the bank works), but it has not left the platform. `payout_clearing` is where money
in flight lives. Its balance must always equal the sum of pending payouts, and reconciliation
checks exactly that. Banks call this a *suspense* or *transit* account.

**Why a separate `payouts` table?** The ledger is append-only; a status changes. Keeping the
mutable state machine out of the ledger means history is never edited: each step adds a new
transaction, and the payout row only points at them. CHECK constraints make it impossible for
the status to disagree with the ledger (§2).

**Resolving safely** ([services/payouts.py](../app/services/payouts.py)):

1. Lock the payout row (`FOR UPDATE`), then read its status. Two resolutions of one payout run
   one after the other, never interleaved.
2. Already in the requested state → return it unchanged (bank callbacks get retried too).
   In the *other* final state → 409: a settled payout cannot fail.
3. Post the settlement or reversal with a deterministic idempotency key, so even a bug that
   skipped step 2 could not post it twice.
4. On a return, lock the wallet and credit it back.

**Lock order.** Payout row first, then wallet. A withdrawal locks the wallet and *inserts* a new
payout, and never locks an existing one, so no cycle (and so no deadlock) is possible.

**The test proves the race, not just the happy path.** `test_racing_settle_and_fail_resolve_a_payout_exactly_once`
holds the payout's lock while 20 settle and fail requests pile up, then releases them at once.
Exactly one wins; everyone else gets 200 (same outcome) or 409 (other outcome); never a 500 and
never two closing transactions. Without the row lock the test fails. (An earlier version of this
test passed even without the lock, because the first request finished before the others had
connected. Forcing the race made the test honest.)

**The simulated bank.** In development, the worker plays the bank
([workers/bank_simulator.py](../app/workers/bank_simulator.py)): it answers payouts after a delay,
and, like a payment provider's magic test card numbers, returns amounts ending in `.13`. It is
switched off in production, where a bank integration would call the same `resolve`.

## 7. Webhooks: the transactional outbox

The naive approach, "commit, then POST to the merchant", fails two ways: the process crashes
between commit and POST and the event is **lost**, or the POST goes out and then the commit fails,
announcing a payment that **never happened**. The outbox fixes both: the event row is inserted
*in the same transaction* as the payment. Both commit or neither does.

```mermaid
flowchart LR
    T[money transaction] -->|same COMMIT| O[(webhook_deliveries<br/>status=pending)]
    O -->|"UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED)<br/>attempts+1, lease 60 s"| W[worker]
    W -->|"POST, signed, no DB transaction open"| R[receiver]
    R -->|2xx| D[delivered]
    R -->|error / timeout| B{attempts < 6?}
    B -->|yes| O2[retry after 10 s · 40 s · 160 s … ≤ 1 h]
    B -->|no| X[dead → /admin/webhooks, manual retry]
    O2 --> O
```

| Concern | Solution |
|---|---|
| Several workers must not send the same event | `FOR UPDATE SKIP LOCKED`: each worker skips rows another has locked, so batches never overlap. |
| A worker crashes mid-delivery | Claiming pushes `next_attempt_at` 60 s ahead (a **lease**). If the worker dies, the lease runs out and another picks the row up. |
| A late worker overwrites a newer result | The outcome is written only `WHERE attempts = <the attempt it claimed>`. |
| The receiver is down | Exponential backoff, then `dead` after 6 attempts, retryable by an operator. |
| A slow receiver holds database resources | The HTTP call happens outside any database transaction. |
| Forged or replayed events | `X-Ledger-Signature: t=…,v1=HMAC-SHA256(secret, "t.body")`, constant-time compare, 5-minute tolerance. |

Delivery is **at-least-once**: a lease can expire while a slow delivery is still in flight, and
exactly-once over a network is impossible. Receivers dedupe on `X-Ledger-Event-Id`, as
[scripts/webhook_receiver.py](../scripts/webhook_receiver.py) shows.

Events: `deposit.completed`, `transfer.completed`, `withdrawal.pending`, `withdrawal.settled`,
`withdrawal.failed`. Payloads never include another user's balance.

## 8. Reconciliation

The auditor that assumes nothing. It runs on a schedule in the worker and on demand from the
admin API, and every check below *should* be impossible to fail. That is the point: it proves
the guarantees hold and notices when someone bypasses them.

| # | Check | What it catches |
|---|---|---|
| 1 | Every transaction has ≥ 2 entries that net to zero | A bypassed or dropped trigger |
| 2 | Each wallet's cached balance = sum of its entries, and ≥ 0 | A hand-edited balance |
| 3 | Each wallet entry's `balance_after` = running sum in `seq` order | A missing, inserted or altered entry anywhere in a history |
| 4 | Each clearing account's balance = sum of its pending payouts | Money in flight that is unaccounted for |
| 5 | Settled payouts are closed by a settlement, failed ones by a reversal, for the payout's amount | A payout status edited by hand |
| 6 | The sum of every entry in the ledger is 0 | Money created or destroyed |

All checks run in one `REPEATABLE READ` transaction, so they see a single consistent snapshot
while payments keep committing. `pg_try_advisory_xact_lock` makes sure only one run happens at a
time across all workers. The job refuses a session that has already run a query, because there
the isolation level would be silently ignored (SQLAlchemy only warns, and the test suite turns
that warning into a failure). Each check has a test that tampers with the database and expects
the report to point at what is wrong.

## 9. History pagination

`GET /accounts/{id}/transactions?limit=20&cursor=…` uses **keyset pagination** on `seq`:
"give me entries older than the last one I saw". `OFFSET` pagination has two problems:

1. **Cost.** `OFFSET 100000` reads and throws away 100,000 rows. A keyset page is one range scan
   on the `(account_id, seq)` index, the same cost on page 1 and page 10,000.
2. **Shifting pages.** A payment arriving while the user scrolls pushes everything down one place,
   so page 2 repeats the last item of page 1. A cursor is anchored to an entry, not a position.
   `test_entries_added_while_paging_do_not_shift_older_pages` checks exactly this.

The cursor is opaque base64 (clients pass it back; they never build one), and garbage is refused
with 400 instead of being trusted. The query fetches `limit + 1` rows to know whether another
page exists without a `COUNT(*)`, which is why the response has `next_cursor` and no total.

## 10. Timeouts and failure handling

A transaction that hangs while holding a wallet's lock would make every request for that wallet
hang behind it, until clients time out and the connection pool runs dry. Every wait is bounded:

| Limit | Value | Set where | When it fires |
|---|---|---|---|
| `lock_timeout` | 3 s | `SET LOCAL` before taking locks | waiting for a wallet or payout lock |
| `statement_timeout` | 15 s | on every connection | a runaway query (reconciliation lifts it for itself) |
| `idle_in_transaction_session_timeout` | 30 s | on every connection | a connection left inside an open transaction: killed, its locks released |

When PostgreSQL gives up (`55P03` lock timeout, `57014` statement timeout, `40P01` deadlock,
`40001` serialization failure), the API answers **503 `TRY_AGAIN`** with `Retry-After: 1`,
not a 500. That is truthful: the transaction was rolled back, nothing was stored, and a retry
with the same `Idempotency-Key` is safe. Every other database error is still a 500, because it
is a bug and must not be disguised. Both behaviours have tests.

`lock_timeout` is set per transaction (`SET LOCAL`) rather than per connection so it can be
tuned without reconnecting, and so a test can lower it to 200 ms to prove the 503 path.

## 11. Security

| Topic | Decision |
|---|---|
| Passwords | bcrypt (cost 12), run in a thread pool: hashing takes ~250 ms of CPU and would otherwise block the event loop. Passwords over bcrypt's 72-byte limit are refused, not silently truncated. |
| Login timing | A dummy hash is checked when the email does not exist, so response time does not reveal which emails are registered. |
| Tokens | Short-lived HS256 JWT (PyJWT). `exp` and `sub` required; `alg: none` rejected. |
| Enumeration | Another user's wallet or payout returns **404**, the same as a missing one, not 403. Sign-up still answers `409 EMAIL_TAKEN`, slowed by its rate limit; closing that fully needs an email round trip. |
| Data leaks | Transfer responses and webhooks never contain the other party's balance (tested). |
| Abuse | Fixed-window rate limits in Redis: per user for mutations and reads, per IP for login and sign-up (each costs a bcrypt hash), and per account for login, so guesses spread over many addresses are slowed too. If Redis is down the limiter **fails open**: a broken limiter should not take payments down. |
| Client address | nginx **overwrites** `X-Forwarded-For` with the address it sees. Appending would let a client put a fake address first and get a fresh login budget per request. In Compose the API port is open to this machine only, so the network can reach it only through nginx. The smoke test tries the fake header. |
| Operators | Admin endpoints need `X-Admin-Key` (constant-time compare) and do not exist when no key is configured. |
| Production config | The app refuses to start in production with default or short secrets, and the simulated bank cannot run there. |
| Errors | Unexpected exceptions return a generic 500 with a `request_id`; the stack trace only goes to the logs. |
| Input | Amounts are strings validated by a regex, never floats. Unknown JSON fields are rejected. IDs are typed UUIDs. Cursors are validated. |

## 12. Observability

- Every request gets an `X-Request-ID`, on every log line (structlog, JSON in production) and in error bodies.
- Prometheus at `/metrics` (API) and `:9100` (worker): request latency by route template;
  transactions by type and outcome (created / replayed / rejected); payouts resolved by outcome;
  503s by cause (`database_busy_total{reason}`); webhook attempts by outcome; reconciliation
  mismatches (alert when > 0).
- `/health` (is the process alive) and `/ready` (can it reach the database) are separate, so a
  database outage takes an instance out of the load balancer without restart loops.

## 13. How it is tested

121 tests, all against real PostgreSQL: row locks, triggers, `SKIP LOCKED`, sequences and
isolation levels are exactly what is being tested, and SQLite has none of them.

| Technique | Example |
|---|---|
| Concurrency by brute force | 100 simultaneous transfers against a balance that covers 50 |
| **Forced races** | Hold a row lock, let 20 requests queue behind it, release them together. Turns "probably races" into "certainly races". |
| **Mutation testing by hand** | Remove the wallet lock, the lock ordering, the second idempotency check or the payout lock: the matching tests fail every time. A test that cannot fail proves nothing. |
| **Model-based randomized testing** | [test_randomized.py](../tests/test_randomized.py): 180 random concurrent operations per seed (transfers, deposits, withdrawals, double-clicks, duplicated bank callbacks) checked against a dictionary of expected balances, then every reconciliation check. Seeds are fixed, so a failure is reproducible. It found the refused-then-accepted idempotency case (§5). |
| Tamper tests | Edit a balance, a running balance or a payout status, add a one-sided entry, or empty the ledger behind the application's back; reconciliation must point at the damage. |
| Migration tests | The suite builds the schema by running every migration down and up. A dedicated test writes history in the *old* schema, out of time order, migrates, and checks the backfilled `seq` and running balances. |
| End to end | [scripts/smoke_test.py](../scripts/smoke_test.py) drives the real stack (API, worker, simulated bank, webhook receiver) in CI with Docker Compose. |
| Strictness | SQLAlchemy warnings fail the suite; lint (ruff, including security rules) runs in CI. |

## 14. Known limits, and what would change at scale

| Today | At larger scale |
|---|---|
| Deposits succeed instantly (simulated) | The same pending → settled pattern as payouts, driven by signed callbacks from a card network or bank |
| The simulated bank decides payouts | A real integration: a settlement file or signed callbacks calling the same `resolve`, plus matching against the bank statement |
| Migration 0002 backfills inside one transaction (≈10 s for 200,000 entries, writes blocked meanwhile) | Online migration: add nullable columns, dual-write from the app, backfill in small batches, then add constraints |
| One PostgreSQL primary | Partition `ledger_entries` by time; shard by account id. The lock order still prevents deadlocks within a shard. |
| A truly hot wallet (a big merchant) serialises on one row lock | Split it into N sub-accounts and spread credits across them |
| Outbox polled by the worker | Change data capture (Debezium) from the WAL into Kafka |
| Full-table reconciliation (~0.9 s for 100,000 transactions) | Incremental reconciliation from a checkpoint (the `seq` column makes this easy), plus bank-statement matching |
| Access token only | Refresh tokens with rotation, and revocation |

## 15. Questions to be ready for

**Fundamentals**
1. *Why not just store a balance?* §1: auditability; every rupee traces to entries.
2. *Why is the bank account's balance negative?* §1: it equals all the money on the platform: wallets plus payouts still in clearing.
3. *What does the database guarantee on its own?* §2: balance, append-only, non-negative, unique keys, payout consistency.

**Concurrency**
4. *Walk me through a transfer.* §3, the sequence diagram.
5. *Two transfers hit the same wallet at once?* Row lock: they run one after the other; the second reads the new balance.
6. *How do you prevent deadlocks?* Consistent lock order, plus a test that fails (195 deadlocks) without it.
7. *Why `FOR NO KEY UPDATE`?* §3: narrowest lock that serialises balance changes without blocking foreign-key checks.
8. *Why not lock the bank account?* §3: the hot account problem.
9. *What if a lock is held forever?* §10: lock and statement timeouts, 503 with Retry-After, safe retry.

**Correctness under failure**
10. *The client times out. What should it do?* Retry with the same idempotency key (§5).
11. *Why check the key twice?* §3: the double-click that spends the whole balance.
12. *Can the same key give two different answers?* Yes, refused then accepted, never the reverse (§5).
13. *Why not publish the webhook right after commit?* §7: lost or phantom events.
14. *Can a webhook arrive twice?* Yes, at-least-once; receivers dedupe by event id.

**Payouts**
15. *Why doesn't a withdrawal just debit the wallet and finish?* §6: banks take time and can return money.
16. *What is the clearing account for, and how do you know it is right?* §6 and check 4 in §8.
17. *The bank's callback and an operator act on one payout at the same time?* §6: row lock, idempotent resolve, forced-race test.

**Data and scale**
18. *Why `seq` instead of `created_at`?* §4: start time is not commit order.
19. *Why cursor pagination?* §9: constant cost and no shifting pages.
20. *How do you know the balances are right?* Constraints, plus six independent reconciliation checks, plus a global sum of zero.
21. *What breaks first under load?* Hot wallets and bcrypt CPU (§14, [benchmarks.md](benchmarks.md)).
22. *How would you migrate a billion-row ledger?* §14: online, batched backfill.
23. *Why PostgreSQL rather than NoSQL?* Multi-row ACID transactions, row locks, constraints and deferred triggers are the whole design.

**Testing**
24. *How do you test race conditions?* §13: brute force, forced races, and mutation checks.
25. *What did your tests find?* The idempotency ordering case (§5), a race test that could not fail (§6), and a silently ignored isolation level (§8).
