import asyncio
import hashlib
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol
from uuid import uuid4

from app.config import Settings
from app.models.schemas import LanguageType, ToneType
from app.services.normalizer import RawUpload


class CacheBackend(Protocol):
    """Protocol for L2 caching and distributed Singleflight locks."""

    async def get_json(self, key: str) -> Any | None: ...

    async def set_json(self, key: str, value: Any, ttl_seconds: int = 86400) -> None: ...

    async def delete(self, key: str) -> None: ...

    async def acquire_lock(self, key: str, ttl_seconds: int = 60) -> str | None: ...

    async def release_lock(self, key: str, token: str) -> None: ...

    async def close(self) -> None: ...


class InMemoryCacheBackend:
    """Async-safe local TTL cache and Singleflight lock fallback when Redis is off."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._store: dict[str, tuple[float, str]] = {}
        self._locks: dict[str, tuple[float, str]] = {}

    def _prune_expired(self, now: float) -> None:
        expired_keys = [k for k, (exp, _) in self._store.items() if exp <= now]
        for key in expired_keys:
            self._store.pop(key, None)
        expired_locks = [k for k, (exp, _) in self._locks.items() if exp <= now]
        for key in expired_locks:
            self._locks.pop(key, None)

    async def get_json(self, key: str) -> Any | None:
        now = time.monotonic()
        async with self._lock:
            self._prune_expired(now)
            entry = self._store.get(key)
            if entry is None:
                return None
            return json.loads(entry[1])

    async def set_json(self, key: str, value: Any, ttl_seconds: int = 86400) -> None:
        now = time.monotonic()
        encoded = json.dumps(value)
        async with self._lock:
            self._prune_expired(now)
            self._store[key] = (now + max(1, ttl_seconds), encoded)

    async def delete(self, key: str) -> None:
        async with self._lock:
            self._store.pop(key, None)

    async def acquire_lock(self, key: str, ttl_seconds: int = 60) -> str | None:
        now = time.monotonic()
        token = uuid4().hex
        async with self._lock:
            self._prune_expired(now)
            if key in self._locks:
                return None
            self._locks[key] = (now + max(1, ttl_seconds), token)
            return token

    async def release_lock(self, key: str, token: str) -> None:
        async with self._lock:
            current = self._locks.get(key)
            if current is not None and current[1] == token:
                self._locks.pop(key, None)

    async def close(self) -> None:
        async with self._lock:
            self._store.clear()
            self._locks.clear()


_RELEASE_LOCK_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
"""


class RedisCacheBackend:
    """Redis-backed L2 cache and distributed Singleflight lock."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def get_json(self, key: str) -> Any | None:
        raw = await self._client.get(key)
        if raw is None:
            return None
        return json.loads(raw)

    async def set_json(self, key: str, value: Any, ttl_seconds: int = 86400) -> None:
        await self._client.set(key, json.dumps(value), ex=max(1, ttl_seconds))

    async def delete(self, key: str) -> None:
        await self._client.delete(key)

    async def acquire_lock(self, key: str, ttl_seconds: int = 60) -> str | None:
        token = uuid4().hex
        acquired = await self._client.set(key, token, nx=True, ex=max(1, ttl_seconds))
        return token if acquired else None

    async def release_lock(self, key: str, token: str) -> None:
        await self._client.eval(_RELEASE_LOCK_LUA, 1, key, token)

    async def close(self) -> None:
        await self._client.aclose()


def create_cache_backend(settings: Settings) -> CacheBackend:
    """Instantiate RedisCacheBackend if redis_url is configured, else InMemoryCacheBackend."""
    if settings.redis_url.strip():
        try:
            import redis.asyncio as redis_async

            client = redis_async.from_url(settings.redis_url.strip(), decode_responses=True)
            return RedisCacheBackend(client)
        except Exception:
            return InMemoryCacheBackend()
    return InMemoryCacheBackend()


def compute_uploads_sha256(uploads: list[RawUpload]) -> str:
    """Compute a deterministic content-addressable SHA-256 digest across uploaded files."""
    digest = hashlib.sha256()
    digest.update(str(len(uploads)).encode("utf-8"))
    for upload in uploads:
        file_hash = hashlib.sha256(upload.content).hexdigest()
        digest.update(f"|{file_hash}".encode())
    return digest.hexdigest()


def session_cache_key(session_id: str) -> str:
    """Build L2 cache key for a SessionInfo object."""
    return f"session:{session_id}"


def walkthrough_cache_key(session_id: str, tone: ToneType, language: LanguageType) -> str:
    """Build L2 cache key for a (session_id, tone, language) WalkthroughVariant."""
    return f"walkthrough:{session_id}:{tone}:{language}"


def doc_hash_cache_key(source_hash: str) -> str:
    """Build L2 cache key mapping upload SHA-256 to verified Stage 2/2.5 page blocks."""
    return f"doc_hash:{source_hash}"


def quantize_box(box: list[int], step: int = 10) -> list[int]:
    """Quantize [ymin, xmin, ymax, xmax] onto a coarse grid (default 1% = 10 units)."""
    return [min(1000, max(0, round(val / step) * step)) for val in box]


def ask_cache_key(
    *,
    doc_key: str,
    page_number: int,
    selected_box: list[int],
    question: str,
    tone: ToneType,
    language: LanguageType,
) -> str:
    """Build L2 cache key for Circle & Ask using quantized box and normalized question."""
    qbox = quantize_box(selected_box)
    norm_q = " ".join(question.lower().split())
    payload = f"{doc_key}|{page_number}|{qbox}|{norm_q}|{tone}|{language}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"ask:{digest}"


def singleflight_lock_key(scope: str, *parts: str) -> str:
    """Build distributed lock key for Singleflight request coalescing."""
    joined = ":".join(parts)
    return f"lock:{scope}:{joined}"


class SingleflightInProgressError(RuntimeError):
    """Raised when an identical in-flight operation holds the Singleflight lock."""


@asynccontextmanager
async def singleflight_guard(
    cache: CacheBackend,
    lock_key: str,
    *,
    ttl_seconds: int = 60,
    wait_seconds: float = 0.0,
    poll_interval: float = 0.05,
) -> AsyncIterator[bool]:
    """Acquire a Singleflight lock; yields True if acquired, or False after wait if released."""
    token = await cache.acquire_lock(lock_key, ttl_seconds=ttl_seconds)
    if token is not None:
        try:
            yield True
        finally:
            await cache.release_lock(lock_key, token)
        return

    deadline = time.monotonic() + max(0.0, wait_seconds)
    while time.monotonic() < deadline:
        await asyncio.sleep(poll_interval)
        retry_token = await cache.acquire_lock(lock_key, ttl_seconds=ttl_seconds)
        if retry_token is not None:
            # Lock cleared by first caller; release immediately and let caller check cache.
            await cache.release_lock(lock_key, retry_token)
            yield False
            return

    raise SingleflightInProgressError(
        "This request is already being processed. Please wait a moment."
    )
