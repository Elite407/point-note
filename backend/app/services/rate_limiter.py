import asyncio
import logging
import math
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from redis.exceptions import RedisError

from app.config import Settings

logger = logging.getLogger(__name__)

_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local cutoff_ms = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, 0, cutoff_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_after = math.ceil(window_ms / 1000)
    if oldest[2] then
        retry_after = math.max(1, math.ceil((tonumber(oldest[2]) + window_ms - now_ms) / 1000))
    end
    return {0, 0, retry_after}
end

redis.call('ZADD', key, now_ms, member)
redis.call('EXPIRE', key, math.ceil(window_ms / 1000) + 5)
return {1, math.max(0, limit - (count + 1)), 0}
"""


@dataclass(frozen=True)
class RateLimitDecision:
    """Result of a sliding-window rate limit check."""

    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter supporting in-memory dev mode and atomic Redis Lua."""

    def __init__(
        self,
        redis_client: Any | None = None,
        window_seconds: int = 60,
        max_buckets: int = 10_000,
    ) -> None:
        self._redis = redis_client
        self._window_seconds = window_seconds
        self._max_buckets = max_buckets
        self._lock = asyncio.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    async def check(self, key: str, *, limit: int) -> RateLimitDecision:
        """Consume one request token for key if under limit within the rolling window."""
        if limit <= 0:
            return RateLimitDecision(allowed=False, limit=limit, remaining=0, retry_after=60)

        if self._redis is not None:
            try:
                return await self._check_redis(key, limit=limit)
            except (RedisError, OSError) as exc:
                logger.warning("Redis rate limiter fallback for %s: %s", key, exc)
        return await self._check_memory(key, limit=limit)

    async def _check_memory(self, key: str, *, limit: int) -> RateLimitDecision:
        now = time.monotonic()
        cutoff = now - float(self._window_seconds)
        async with self._lock:
            # Prune expired timestamps and drop empty buckets so memory stays bounded.
            stale_keys: list[str] = []
            for bucket_key, events in self._buckets.items():
                while events and events[0] <= cutoff:
                    events.popleft()
                if not events:
                    stale_keys.append(bucket_key)
            for stale in stale_keys:
                self._buckets.pop(stale, None)

            events = self._buckets.get(key)
            if events is None:
                if len(self._buckets) >= self._max_buckets:
                    self._buckets.popitem(last=False)
                events = deque()
                self._buckets[key] = events
            else:
                self._buckets.move_to_end(key)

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
        member = f"{now_ms}:{uuid4().hex[:8]}"
        res = await self._redis.eval(
            _SLIDING_WINDOW_LUA,
            1,
            key,
            now_ms,
            window_ms,
            limit,
            member,
        )
        allowed = bool(int(res[0]))
        remaining = int(res[1])
        retry_after = int(res[2])
        return RateLimitDecision(
            allowed=allowed,
            limit=limit,
            remaining=remaining,
            retry_after=retry_after,
        )

    async def close(self) -> None:
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:
                pass


def create_rate_limiter(settings: Settings) -> SlidingWindowRateLimiter:
    """Create a sliding-window rate limiter backed by Redis if configured."""
    if settings.redis_url.strip():
        try:
            import redis.asyncio as redis_async

            client = redis_async.from_url(
                settings.redis_url.strip(),
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=2.0,
            )
            return SlidingWindowRateLimiter(redis_client=client)
        except Exception:
            return SlidingWindowRateLimiter()
    return SlidingWindowRateLimiter()
