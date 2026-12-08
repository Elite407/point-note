import asyncio
import math
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from app.config import Settings


@dataclass(frozen=True)
class RateLimitDecision:
    """Result of a sliding-window rate limit check."""

    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter supporting in-memory dev mode and Redis sorted sets."""

    def __init__(self, redis_client: Any | None = None, window_seconds: int = 60) -> None:
        self._redis = redis_client
        self._window_seconds = window_seconds
        self._lock = asyncio.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    async def check(self, key: str, *, limit: int) -> RateLimitDecision:
        """Consume one request token for key if under limit within the rolling window."""
        if limit <= 0:
            return RateLimitDecision(allowed=False, limit=limit, remaining=0, retry_after=60)

        if self._redis is not None:
            return await self._check_redis(key, limit=limit)
        return await self._check_memory(key, limit=limit)

    async def _check_memory(self, key: str, *, limit: int) -> RateLimitDecision:
        now = time.monotonic()
        cutoff = now - float(self._window_seconds)
        async with self._lock:
            events = self._buckets[key]
            while events and events[0] <= cutoff:
                events.popleft()

            if len(events) >= limit:
                oldest = events[0]
                retry_after = max(1, math.ceil((oldest + self._window_seconds) - now))
                return RateLimitDecision(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    retry_after=retry_after,
                )

            events.append(now)
            remaining = max(0, limit - len(events))
            return RateLimitDecision(
                allowed=True,
                limit=limit,
                remaining=remaining,
                retry_after=0,
            )

    async def _check_redis(self, key: str, *, limit: int) -> RateLimitDecision:
        now_ms = int(time.time() * 1000)
        window_ms = self._window_seconds * 1000
        cutoff_ms = now_ms - window_ms
        member = f"{now_ms}:{uuid4().hex[:8]}"

        pipe = self._redis.pipeline()
        pipe.zremrangebyscore(key, 0, cutoff_ms)
        pipe.zcard(key)
        _, current_count = await pipe.execute()

        if int(current_count) >= limit:
            oldest_items = await self._redis.zrange(key, 0, 0, withscores=True)
            retry_after = self._window_seconds
            if oldest_items:
                oldest_ms = int(oldest_items[0][1])
                retry_after = max(1, math.ceil((oldest_ms + window_ms - now_ms) / 1000.0))
            return RateLimitDecision(
                allowed=False,
                limit=limit,
                remaining=0,
                retry_after=retry_after,
            )

        add_pipe = self._redis.pipeline()
        add_pipe.zadd(key, {member: now_ms})
        add_pipe.expire(key, self._window_seconds + 5)
        await add_pipe.execute()

        remaining = max(0, limit - (int(current_count) + 1))
        return RateLimitDecision(
            allowed=True,
            limit=limit,
            remaining=remaining,
            retry_after=0,
        )


def create_rate_limiter(settings: Settings) -> SlidingWindowRateLimiter:
    """Create a sliding-window rate limiter backed by Redis if configured."""
    if settings.redis_url.strip():
        try:
            import redis.asyncio as redis_async

            client = redis_async.from_url(settings.redis_url.strip(), decode_responses=True)
            return SlidingWindowRateLimiter(redis_client=client)
        except Exception:
            return SlidingWindowRateLimiter()
    return SlidingWindowRateLimiter()
