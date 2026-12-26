"""Application settings, loaded from environment variables (and `.env` in development)."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Used only so the app starts out of the box in development. Production refuses to boot with it.
INSECURE_DEV_SECRET = 'dev-only-insecure-secret-change-me'  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8', extra='ignore')

    environment: Literal['development', 'test', 'production'] = 'development'
    log_level: str = 'INFO'

    # --- Database -------------------------------------------------------------------------
    database_url: str = 'postgresql+asyncpg://postgres:postgres@localhost:5432/payment_ledger'
    db_pool_size: int = 10
    db_max_overflow: int = 20
    # How long a request may wait for a wallet's row lock before giving up with 503.
    db_lock_timeout_ms: int = 3000
    # Upper bound on any single SQL statement from the API (reconciliation lifts it for itself).
    db_statement_timeout_ms: int = 15000
    # A connection that sits inside an open transaction this long is killed, releasing its locks.
    db_idle_in_transaction_timeout_ms: int = 30000

    # --- Auth -----------------------------------------------------------------------------
    jwt_secret: str = INSECURE_DEV_SECRET
    jwt_ttl_minutes: int = 60
    # Protects /api/v1/admin/*. When unset, the admin API is disabled entirely.
    admin_api_key: str | None = None

    # Browser origins allowed to call the API directly (the bundled frontend uses a same-origin proxy).
    cors_origins: list[str] = ['http://localhost:5173']

    # --- Money rules ----------------------------------------------------------------------
    max_transaction_amount: Decimal = Decimal('1000000.00')

    # --- Rate limiting --------------------------------------------------------------------
    # When REDIS_URL is unset, limits are kept in process memory (fine for one API process).
    redis_url: str | None = None
    rate_limit_enabled: bool = True
    rate_limit_mutations_per_minute: int = 60
    rate_limit_reads_per_minute: int = 300
    rate_limit_logins_per_minute: int = 10  # per client IP
    rate_limit_logins_per_account_per_minute: int = 20  # per email, from any number of IPs
    rate_limit_signups_per_minute: int = 10  # per client IP

    # --- Webhooks (transactional outbox) ---------------------------------------------------
    # When unset, no webhook events are recorded.
    webhook_url: str | None = None
    webhook_secret: str = INSECURE_DEV_SECRET
    webhook_max_attempts: int = 6
    webhook_timeout_seconds: float = 5.0

    # --- Background worker ----------------------------------------------------------------
    worker_poll_interval_seconds: float = 1.0
    reconciliation_interval_seconds: int = 3600
    worker_metrics_port: int | None = 9100

    # --- Payouts ----------------------------------------------------------------------------
    # The bank simulator (app/workers/bank_simulator.py) answers payouts after this delay. It
    # stands in for a real bank integration, so it never runs in production.
    simulated_bank_enabled: bool = True
    payout_settlement_delay_seconds: int = 10

    @model_validator(mode='after')
    def _refuse_insecure_production_config(self) -> Settings:
        if self.environment == 'production':
            self.simulated_bank_enabled = False
            for name in ('jwt_secret', 'webhook_secret'):
                value = getattr(self, name)
                if value == INSECURE_DEV_SECRET or len(value) < 32:
                    raise ValueError(f'{name.upper()} must be a random value of at least 32 characters in production')
        return self


settings = Settings()
