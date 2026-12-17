from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models._time import utcnow


class ReconciliationLog(Base):
    """The result of one run of the reconciliation job (see app/jobs/reconciliation.py)."""

    __tablename__ = 'reconciliation_logs'

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    status: Mapped[str] = mapped_column(String(20))
    accounts_checked: Mapped[int] = mapped_column(Integer)
    transactions_checked: Mapped[int] = mapped_column(Integer)
    mismatches_found: Mapped[int] = mapped_column(Integer)
    details: Mapped[dict] = mapped_column(JSONB)
    duration_ms: Mapped[int] = mapped_column(Integer)
