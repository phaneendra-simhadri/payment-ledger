"""Prometheus metrics, served at GET /metrics.

Counters are per process. With several API processes, Prometheus scrapes each one and sums
them, which is the normal way to run it.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUEST_DURATION = Histogram(
    'http_request_duration_seconds',
    'HTTP request latency by route template.',
    ['method', 'route', 'status'],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

LEDGER_TRANSACTIONS = Counter(
    'ledger_transactions_total',
    'Money movement requests by type and outcome (created, replayed, rejected).',
    ['type', 'outcome'],
)

WEBHOOK_ATTEMPTS = Counter(
    'webhook_delivery_attempts_total',
    'Webhook delivery attempts by outcome (delivered, retry, dead).',
    ['outcome'],
)

RECONCILIATION_MISMATCHES = Gauge(
    'reconciliation_mismatches',
    'Mismatches found by the most recent reconciliation run. Anything above 0 should page someone.',
)

PAYOUTS_RESOLVED = Counter(
    'payouts_resolved_total',
    'Payouts the bank settled or returned.',
    ['outcome'],
)

DATABASE_BUSY = Counter(
    'database_busy_total',
    'Requests answered 503 because the database gave up waiting (lock timeout, statement timeout, deadlock).',
    ['reason'],
)
