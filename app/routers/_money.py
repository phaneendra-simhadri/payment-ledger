"""Shared by the three money endpoints (deposits, withdrawals, transfers)."""

from __future__ import annotations

from typing import Any

from fastapi import Response

from app.schemas.common import ErrorResponse
from app.schemas.transaction import TransactionOut
from app.services.ledger import PostingResult

REPLAY_HEADER = 'Idempotent-Replayed'

# Documented in the OpenAPI page (/docs).
MONEY_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {'model': ErrorResponse, 'description': 'Idempotency-Key header missing or malformed'},
    401: {'model': ErrorResponse, 'description': 'Missing or invalid access token'},
    404: {'model': ErrorResponse, 'description': 'Account or recipient not found'},
    409: {'model': ErrorResponse, 'description': 'Idempotency-Key reused for a different request'},
    422: {'model': ErrorResponse, 'description': 'Invalid input, currency mismatch or insufficient funds'},
    429: {'model': ErrorResponse, 'description': 'Rate limited'},
    503: {'model': ErrorResponse, 'description': 'Busy (lock or statement timeout): retry with the same Idempotency-Key'},
}


def respond(response: Response, result: PostingResult) -> TransactionOut:
    # A replay returns the original result, with this header telling the client nothing new happened.
    response.headers[REPLAY_HEADER] = 'true' if result.replayed else 'false'
    return result.transaction
