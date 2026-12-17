"""The background worker process:  python -m app.workers.main

It loops forever, doing three jobs:
  * delivering due webhook events from the outbox (every `worker_poll_interval_seconds` while idle)
  * answering due payouts as the simulated bank (development and demos only)
  * running reconciliation every `reconciliation_interval_seconds`

Any number of copies can run side by side: SKIP LOCKED spreads the webhook work between them,
payout resolution locks each payout and is idempotent, and an advisory lock lets only one of
them reconcile at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time

import httpx
import structlog
from prometheus_client import start_http_server

from app.config import settings
from app.database import SessionLocal, engine
from app.jobs.reconciliation import ReconciliationAlreadyRunning, run_reconciliation
from app.logging_setup import configure_logging
from app.workers.bank_simulator import answer_due_payouts
from app.workers.webhook_tasks import dispatch_due

logger = structlog.get_logger('worker')


async def run(stop: asyncio.Event) -> None:
    next_reconciliation = time.monotonic()  # reconcile once at startup
    async with httpx.AsyncClient() as client:
        while not stop.is_set():
            claimed = 0
            try:
                claimed = await dispatch_due(SessionLocal, client)
                if settings.simulated_bank_enabled:
                    claimed += await answer_due_payouts(SessionLocal)
                if time.monotonic() >= next_reconciliation:
                    next_reconciliation = time.monotonic() + settings.reconciliation_interval_seconds
                    async with SessionLocal() as session:
                        with contextlib.suppress(ReconciliationAlreadyRunning):
                            await run_reconciliation(session)
            except Exception:
                # Keep the worker alive through a database restart or a bad row; log and retry.
                logger.exception('worker_iteration_failed')

            if claimed == 0:  # nothing to do right now: sleep, but wake up immediately on shutdown
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_interval_seconds)
    await engine.dispose()


def main() -> None:
    configure_logging()
    if settings.worker_metrics_port:
        start_http_server(settings.worker_metrics_port)
    logger.info('worker_started', webhook_url=settings.webhook_url, simulated_bank=settings.simulated_bank_enabled)

    async def runner() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            # Graceful shutdown: finish the current batch, then exit. (Not supported on Windows,
            # where Ctrl+C raises KeyboardInterrupt instead.)
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop.set)
        await run(stop)

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(runner())
    logger.info('worker_stopped')


if __name__ == '__main__':
    main()
