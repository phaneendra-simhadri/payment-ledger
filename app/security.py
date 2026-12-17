"""Passwords, access tokens and the auth dependencies used by the routers."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from uuid import UUID

import bcrypt
import jwt
import structlog
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.database import get_session
from app.errors import ApiError
from app.models import User

JWT_ALGORITHM = 'HS256'
# Cheap hashing in tests; the real cost factor everywhere else.
BCRYPT_ROUNDS = 4 if settings.environment == 'test' else 12

# Checked against when the email does not exist, so a failed login takes the same time whether
# or not the account exists (otherwise response time would reveal which emails are registered).
_DUMMY_HASH = bcrypt.hashpw(b'dummy-password', bcrypt.gensalt(BCRYPT_ROUNDS))


# bcrypt is deliberately slow (~250 ms at cost 12). Running it on the event loop would freeze
# every other request on this process, so it runs in a worker thread.
async def hash_password(password: str) -> str:
    hashed = await run_in_threadpool(bcrypt.hashpw, password.encode(), bcrypt.gensalt(BCRYPT_ROUNDS))
    return hashed.decode()


async def verify_password(password: str, password_hash: str | None) -> bool:
    candidate = password_hash.encode() if password_hash else _DUMMY_HASH
    matches = await run_in_threadpool(bcrypt.checkpw, password.encode(), candidate)
    return matches and password_hash is not None


def create_access_token(user_id: UUID) -> tuple[str, int]:
    now = datetime.now(UTC)
    ttl = timedelta(minutes=settings.jwt_ttl_minutes)
    claims = {'sub': str(user_id), 'iat': now, 'exp': now + ttl}
    return jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM), int(ttl.total_seconds())


def _unauthorized(message: str) -> ApiError:
    return ApiError(401, 'UNAUTHORIZED', message)


def decode_access_token(token: str) -> UUID:
    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=[JWT_ALGORITHM], options={'require': ['sub', 'exp']})
        return UUID(claims['sub'])
    except jwt.ExpiredSignatureError as exc:
        raise _unauthorized('Access token has expired') from exc
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise _unauthorized('Access token is invalid') from exc


_bearer = HTTPBearer(auto_error=False)


async def current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if credentials is None:
        raise _unauthorized('Missing bearer token')
    user = await session.get(User, decode_access_token(credentials.credentials))
    if user is None:
        raise _unauthorized('User no longer exists')
    request.state.user_id = user.id
    structlog.contextvars.bind_contextvars(user_id=str(user.id))
    return user


async def require_admin(x_admin_key: str | None = Header(default=None)) -> None:
    if not settings.admin_api_key:
        raise ApiError(404, 'NOT_FOUND', 'Not Found')
    if x_admin_key is None or not hmac.compare_digest(x_admin_key, settings.admin_api_key):
        raise ApiError(403, 'FORBIDDEN', 'A valid X-Admin-Key header is required')
