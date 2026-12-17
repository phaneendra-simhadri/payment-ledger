"""Fixed-window rate limiting.

Each (subject, window) pair gets a counter, for example `ratelimit:mutation:<user>:<minute number>`.
Every request increments the counter. Past the limit, the API answers 429 with Retry-After.

With REDIS_URL set, counters live in Redis and are shared by every API process. Without it they
live in this process's memory, which is correct only for a single process (local development).
If Redis is unreachable, requests are allowed through (fail open): a broken rate limiter should
not take the payment API down with it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import structlog
from fastapi import Depends, Request
from redis import asyncio as redis_asyncio
from redis.exceptions import RedisError

from app.config import settings
from app.errors import ApiError
from app.models import User
from app.security import current_user

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: int


class RateLimiter:
    def __init__(self, redis_url: str | None) -> None:
        self.redis = redis_asyncio.from_url(redis_url) if redis_url else None
        self._memory: dict[str, int] = {}
        self._memory_window: int | None = None

    async def hit(self, subject: str, limit: int, window_seconds: int = 60) -> Decision:
        now = time.time()
        window = int(now // window_seconds)
        retry_after = max(1, int(window_seconds - now % window_seconds))
        key = f'ratelimit:{subject}:{window}'

        if self.redis is not None:
            try:
                async with self.redis.pipeline(transaction=True) as pipe:
                    pipe.incr(key)
                    pipe.expire(key, window_seconds)
                    count, _ = await pipe.execute()
            except RedisError as exc:
                logger.warning('rate_limiter_unavailable', error=str(exc))
                return Decision(True, 0)
        else:
            if self._memory_window != window:  # a new window: forget the old counters
                self._memory.clear()
                self._memory_window = window
            count = self._memory[key] = self._memory.get(key, 0) + 1

        return Decision(count <= limit, retry_after)

    async def ping(self) -> bool:
        if self.redis is None:
            return True
        try:
            return bool(await self.redis.ping())
        except RedisError:
            return False

    async def close(self) -> None:
        if self.redis is not None:
            await self.redis.aclose()


limiter = RateLimiter(settings.redis_url)


async def _enforce(subject: str, limit: int) -> None:
    if not settings.rate_limit_enabled:
        return
    decision = await limiter.hit(subject, limit)
    if not decision.allowed:
        raise ApiError(
            429, 'RATE_LIMITED', f'Too many requests. Retry in {decision.retry_after}s.',
            headers={'Retry-After': str(decision.retry_after)},
        )


async def limit_mutations(user: User = Depends(current_user)) -> User:
    await _enforce(f'mutation:{user.id}', settings.rate_limit_mutations_per_minute)
    return user


async def limit_reads(user: User = Depends(current_user)) -> User:
    await _enforce(f'read:{user.id}', settings.rate_limit_reads_per_minute)
    return user


async def limit_logins(request: Request) -> None:
    # Login is unauthenticated, so the limit is per client IP. It slows down password guessing.
    client_ip = request.client.host if request.client else 'unknown'
    await _enforce(f'login:{client_ip}', settings.rate_limit_logins_per_minute)
