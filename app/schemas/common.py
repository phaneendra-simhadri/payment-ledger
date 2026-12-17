from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict

from app.config import settings
from app.domain import format_money

# Amounts travel as strings ("125.50"), never as JSON floats, so no precision is lost in
# transit. Up to 16 integer digits and at most 2 decimals, which fits NUMERIC(18, 2).
_AMOUNT_RE = re.compile(r'(0|[1-9]\d{0,15})(\.\d{1,2})?')


def parse_amount(value: object) -> Decimal:
    if not isinstance(value, str) or not _AMOUNT_RE.fullmatch(value):
        raise ValueError('amount must be a string such as "125.50", with at most 2 decimal places')
    amount = Decimal(value)
    if amount <= 0:
        raise ValueError('amount must be greater than 0')
    if amount > settings.max_transaction_amount:
        raise ValueError(f'amount must not exceed {format_money(settings.max_transaction_amount)}')
    return amount


Amount = Annotated[Decimal, BeforeValidator(parse_amount)]


class RequestModel(BaseModel):
    """Base for request bodies: unknown fields are rejected instead of silently ignored."""

    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class ErrorResponse(BaseModel):
    error: str
    message: str
    request_id: str | None = None
