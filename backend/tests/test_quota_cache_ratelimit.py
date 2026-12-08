import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from app.config import Settings
from app.db import get_connection, init_db, record_usage, set_user_plan
from app.services.cache import (
    InMemoryCacheBackend,
    RedisCacheBackend,
    SingleflightInProgressError,
    ask_cache_key,
    compute_uploads_sha256,
    quantize_box,
    singleflight_guard,
)
from app.services.gateway import LLMGateway, UpstreamUnavailableError
from app.services.normalizer import RawUpload
from app.services.quota import PlanEntitlementError, QuotaExceededError, QuotaGuard
from app.services.rate_limiter import SlidingWindowRateLimiter


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="dummy-platform-key-9999",
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "app.db",
        free_session_credits=6,
        free_daily_credits=10,
        free_weekly_credits=14,
        free_max_pages=5,
        llm_max_retries=2,
        circuit_breaker_failures=3,
        circuit_breaker_cooldown_seconds=30,
    )


def test_quota_guard_windows_and_atomic_reservations(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    init_db(settings.db_path)
    guard = QuotaGuard(settings)
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

    # Seed 4 credits 2 days ago (counts toward weekly=14, not daily=10 or session=6)
    with get_connection(settings.db_path) as conn:
        record_usage(
            conn,
            user_id="u-free",
            session_id="old-sess",
            stage="stage4",
            key_mode="platform",
            model="gemini-2.5-flash",
            prompt_tokens=1000,
            candidates_tokens=200,
            cached_tokens=0,
            credits_charged=4,
            created_at=now - timedelta(days=2),
        )

    status = asyncio.run(guard.get_status(user_id="u-free", session_id="s1", now=now))
    assert status.session.remaining == 6
    assert status.daily.remaining == 10
    assert status.weekly.remaining == 10

    # Concurrent atomic reservations: each asks for 4 credits against session cap 6 ->
    # only 1 succeeds, the 2nd hits QuotaExceededError!
    async def _race() -> tuple[int, int]:
        results = await asyncio.gather(
            guard.check_and_reserve(
                user_id="u-free", session_id="s1", estimated_credits=4, now=now
            ),
            guard.check_and_reserve(
                user_id="u-free", session_id="s1", estimated_credits=4, now=now
            ),
            return_exceptions=True,
        )
        ok = sum(1 for r in results if not isinstance(r, BaseException))
        err = sum(1 for r in results if isinstance(r, QuotaExceededError))
        for r in results:
            if not isinstance(r, BaseException):
                await guard.release(r)
        return ok, err

    ok_count, err_count = asyncio.run(_race())
    assert ok_count == 1
    assert err_count == 1


def test_quota_guard_plan_entitlements_and_byok_bypass(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    init_db(settings.db_path)
    guard = QuotaGuard(settings)

    # Free user blocked on >5 pages and non-friend tones
    with pytest.raises(PlanEntitlementError, match="limit of 5 pages"):
        asyncio.run(
            guard.check_and_reserve(
                user_id="u1", session_id="s1", estimated_credits=2, page_count=6
            )
        )
    with pytest.raises(PlanEntitlementError, match="Student Pro"):
        asyncio.run(
            guard.check_and_reserve(user_id="u1", session_id="s1", estimated_credits=1, tone="prof")
        )

    # BYOK bypasses credit cap and unlocks Pro tones/20 pages
    res = asyncio.run(
        guard.check_and_reserve(
            user_id="u1",
            session_id="s1",
            estimated_credits=500,
            header_byok_key="dummy-user-key-9999",
            page_count=15,
            tone="prof",
            language="hinglish",
        )
    )
    assert res.key_mode == "byok"
    assert res.credits_reserved == 0

    # Pro tier unlocks tones and 20 pages via managed credits
    with get_connection(settings.db_path) as conn:
        set_user_plan(conn, "u-pro", "pro")
    pro_res = asyncio.run(
        guard.check_and_reserve(
            user_id="u-pro",
            session_id="s2",
            estimated_credits=3,
            page_count=12,
            tone="exam_cram",
            language="hinglish",
        )
    )
    assert pro_res.key_mode == "platform"
    asyncio.run(guard.release(pro_res))


def test_cache_sha256_quantized_ask_and_singleflight() -> None:
    uploads_a = [RawUpload(filename="a.pdf", content=b"hello-pdf")]
    uploads_b = [RawUpload(filename="renamed.pdf", content=b"hello-pdf")]
    assert compute_uploads_sha256(uploads_a) == compute_uploads_sha256(uploads_b)

    assert quantize_box([123, 456, 789, 994]) == [120, 460, 790, 990]
    k1 = ask_cache_key(
        doc_key="h1",
        page_number=1,
        selected_box=[121, 459, 788, 991],
        question="  Why   This? ",
        tone="friend",
        language="english",
    )
    k2 = ask_cache_key(
        doc_key="h1",
        page_number=1,
        selected_box=[124, 462, 792, 989],
        question="why this?",
        tone="friend",
        language="english",
    )
    assert k1 == k2

    cache = InMemoryCacheBackend()

    async def _test_singleflight() -> None:
        await cache.set_json("k", {"v": 1}, ttl_seconds=60)
        assert await cache.get_json("k") == {"v": 1}

        async with singleflight_guard(cache, "lock:test", ttl_seconds=30) as acquired:
            assert acquired is True
            with pytest.raises(SingleflightInProgressError):
                async with singleflight_guard(
                    cache, "lock:test", ttl_seconds=30, wait_seconds=0.05
                ):
                    pass

        # Now lock is released and can be acquired again
        async with singleflight_guard(cache, "lock:test", ttl_seconds=30) as acquired_again:
            assert acquired_again is True

    asyncio.run(_test_singleflight())


def test_redis_cache_backend_with_mock_client() -> None:
    store: dict[str, str] = {}

    class _FakeRedis:
        async def get(self, key: str) -> str | None:
            return store.get(key)

        async def set(self, key: str, val: str, nx: bool = False, ex: int | None = None) -> bool:
            if nx and key in store:
                return False
            store[key] = val
            return True

        async def delete(self, key: str) -> int:
            return 1 if store.pop(key, None) is not None else 0

        async def eval(self, script: str, numkeys: int, key: str, token: str) -> int:
            if store.get(key) == token:
                store.pop(key, None)
                return 1
            return 0

        async def aclose(self) -> None:
            store.clear()

    backend = RedisCacheBackend(_FakeRedis())

    async def _run() -> None:
        await backend.set_json("sess:1", {"ok": True})
        assert await backend.get_json("sess:1") == {"ok": True}
        tok = await backend.acquire_lock("lock:1")
        assert tok is not None
        assert await backend.acquire_lock("lock:1") is None
        await backend.release_lock("lock:1", tok)
        assert await backend.acquire_lock("lock:1") is not None
        await backend.close()

    asyncio.run(_run())


def test_rate_limiter_sliding_window() -> None:
    limiter = SlidingWindowRateLimiter(window_seconds=60)

    async def _run() -> None:
        d1 = await limiter.check("upload:u1", limit=2)
        d2 = await limiter.check("upload:u1", limit=2)
        d3 = await limiter.check("upload:u1", limit=2)
        assert d1.allowed is True and d1.remaining == 1
        assert d2.allowed is True and d2.remaining == 0
        assert d3.allowed is False and d3.retry_after >= 1

    asyncio.run(_run())


def test_gateway_retries_transient_errors_and_trips_circuit_breaker(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    sleeps: list[float] = []
    attempts = 0

    def flaky_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                nonlocal attempts
                attempts += 1
                if attempts < 3:
                    raise RuntimeError("503 Service Unavailable")
                return SimpleNamespace(
                    parsed=None,
                    text="Recovered",
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=100,
                        candidates_token_count=20,
                        cached_content_token_count=0,
                        total_token_count=120,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gw = LLMGateway(settings, client_factory=flaky_factory, sleep_fn=sleeps.append)
    out, _, _ = gw.generate(user_id="u1", stage="test", contents="hi")
    assert out == "Recovered"
    assert attempts == 3
    assert len(sleeps) == 2

    # Permanent failure threshold trips circuit breaker (3 consecutive transient failures)
    def down_factory(_: str) -> object:
        class _DownModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                raise RuntimeError("429 Resource Exhausted")

        return SimpleNamespace(models=_DownModels())

    down_gw = LLMGateway(settings, client_factory=down_factory, sleep_fn=lambda _: None)
    with pytest.raises(UpstreamUnavailableError, match="temporarily unavailable"):
        down_gw.generate(user_id="u1", stage="test", contents="hi")
    with pytest.raises(UpstreamUnavailableError, match="circuit breaker open"):
        down_gw.generate(user_id="u1", stage="test", contents="hi")
