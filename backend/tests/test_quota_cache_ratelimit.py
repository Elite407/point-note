import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from redis.exceptions import ConnectionError as RedisConnectionError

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
from app.services.gateway import LLMGateway, UpstreamUnavailableError, save_user_byok_key
from app.services.normalizer import RawUpload
from app.services.quota import (
    InvalidByokKeyError,
    PlanEntitlementError,
    QuotaExceededError,
    QuotaGuard,
)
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


def test_quota_guard_windows_atomic_reconciliation_and_daily_weekly_caps(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    init_db(settings.db_path)
    guard = QuotaGuard(settings)
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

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

    # Check record_spend_sync avoids double counting when ledger commits mid-reservation
    async def _reconcile_check() -> None:
        res = await guard.check_and_reserve(
            user_id="u-free", session_id="s1", estimated_credits=4, now=now
        )
        mid_status = await guard.get_status(user_id="u-free", session_id="s1", now=now)
        assert mid_status.session.remaining == 2
        with get_connection(settings.db_path) as conn:
            record_usage(
                conn,
                user_id="u-free",
                session_id="s1",
                stage="stage2",
                key_mode="platform",
                model="gemini-2.5-flash",
                prompt_tokens=1000,
                candidates_tokens=100,
                cached_tokens=0,
                credits_charged=2,
                created_at=now,
            )
        guard.record_spend_sync(res, 2)
        after_commit = await guard.get_status(user_id="u-free", session_id="s1", now=now)
        # 2 committed + 2 remaining reserved = 4 total used (NOT 6!)
        assert after_commit.session.used == 4
        assert after_commit.session.remaining == 2
        await guard.release(res)

    asyncio.run(_reconcile_check())

    # Atomic race check (2 remaining in s1; 4 requested twice in s2 where session cap=6)
    async def _race() -> tuple[int, int]:
        results = await asyncio.gather(
            guard.check_and_reserve(
                user_id="u-free", session_id="s2", estimated_credits=4, now=now
            ),
            guard.check_and_reserve(
                user_id="u-free", session_id="s2", estimated_credits=4, now=now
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

    # Daily & weekly window exhaustion
    with get_connection(settings.db_path) as conn:
        record_usage(
            conn,
            user_id="u-daily",
            session_id="s-a",
            stage="stage2",
            key_mode="platform",
            model="gemini-2.5-flash",
            prompt_tokens=1000,
            candidates_tokens=100,
            cached_tokens=0,
            credits_charged=9,
            created_at=now - timedelta(hours=1),
        )
    with pytest.raises(QuotaExceededError) as exc_daily:
        asyncio.run(
            guard.check_and_reserve(
                user_id="u-daily", session_id="s-b", estimated_credits=3, now=now
            )
        )
    assert exc_daily.value.window == "daily"


def test_quota_guard_plan_entitlements_and_byok_validation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    init_db(settings.db_path)
    guard = QuotaGuard(
        settings,
        byok_validator=lambda key: key == "valid-user-byok-key-1234",
    )

    with pytest.raises(InvalidByokKeyError):
        asyncio.run(
            guard.check_and_reserve(
                user_id="u1",
                session_id="s1",
                estimated_credits=1,
                header_byok_key="fake-header-key",
                page_count=15,
            )
        )

    with pytest.raises(PlanEntitlementError, match="limit is 5 pages"):
        asyncio.run(
            guard.check_and_reserve(
                user_id="u1", session_id="s1", estimated_credits=2, page_count=6
            )
        )
    with pytest.raises(PlanEntitlementError, match="own Gemini key"):
        asyncio.run(
            guard.check_and_reserve(
                user_id="u1", session_id="s1", estimated_credits=1, tone="prof"
            )
        )

    # Valid BYOK pins key on reservation and unlocks 20 pages + Pro tones
    res = asyncio.run(
        guard.check_and_reserve(
            user_id="u1",
            session_id="s1",
            estimated_credits=500,
            header_byok_key="valid-user-byok-key-1234",
            page_count=15,
            tone="prof",
            language="hinglish",
        )
    )
    assert res.key_mode == "byok"
    assert res.pinned_api_key == "valid-user-byok-key-1234"

    # Saved encrypted BYOK in SQLite also bypasses limits cleanly
    with get_connection(settings.db_path) as conn:
        save_user_byok_key(
            conn,
            user_id="u-saved",
            raw_key="valid-user-byok-key-1234",
            encryption_key=settings.byok_encryption_key,
        )
    saved_res = asyncio.run(
        guard.check_and_reserve(
            user_id="u-saved",
            session_id="s-saved",
            estimated_credits=100,
            page_count=10,
            tone="prof",
        )
    )
    assert saved_res.key_mode == "byok"
    assert saved_res.pinned_api_key == "valid-user-byok-key-1234"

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


def test_cache_sha256_quantized_ask_ttl_and_singleflight_coalescing() -> None:
    uploads_a = [RawUpload(filename="a.pdf", content=b"hello-pdf")]
    uploads_b = [RawUpload(filename="renamed.pdf", content=b"hello-pdf")]
    assert compute_uploads_sha256(uploads_a) == compute_uploads_sha256(uploads_b)

    # Small boxes quantize outward without collapsing to zero area
    assert quantize_box([101, 201, 104, 204]) == [100, 200, 110, 210]
    assert quantize_box([123, 456, 789, 994]) == [120, 450, 790, 1000]

    # Different users or sessions produce isolated ask_cache_key values
    k_user_a = ask_cache_key(
        user_id="u1",
        session_id="s1",
        layout_hash="lh1",
        page_number=1,
        selected_box=[121, 451, 788, 991],
        question="  Why   This? ",
        tone="friend",
        language="english",
    )
    k_user_b = ask_cache_key(
        user_id="u2",
        session_id="s1",
        layout_hash="lh1",
        page_number=1,
        selected_box=[121, 451, 788, 991],
        question="why this?",
        tone="friend",
        language="english",
    )
    assert k_user_a != k_user_b

    cache = InMemoryCacheBackend()

    async def _test_cache_and_singleflight() -> None:
        await cache.set_json("short-ttl", {"ok": True}, ttl_seconds=1)
        assert await cache.get_json("short-ttl") == {"ok": True}
        await asyncio.sleep(1.05)
        assert await cache.get_json("short-ttl") is None

        results: list[bool] = []

        async def _leader() -> None:
            async with singleflight_guard(cache, "lock:coal", ttl_seconds=30) as acquired:
                results.append(acquired)
                await asyncio.sleep(0.12)

        async def _waiter() -> None:
            await asyncio.sleep(0.02)
            async with singleflight_guard(
                cache, "lock:coal", ttl_seconds=30, wait_seconds=1.0
            ) as acquired:
                results.append(acquired)

        await asyncio.gather(_leader(), _waiter())
        assert results == [True, False]

        async with singleflight_guard(cache, "lock:busy", ttl_seconds=30):
            with pytest.raises(SingleflightInProgressError):
                async with singleflight_guard(
                    cache, "lock:busy", ttl_seconds=30, wait_seconds=0.05
                ):
                    pass

    asyncio.run(_test_cache_and_singleflight())


def test_redis_cache_and_rate_limiter_fallback_and_lua() -> None:
    store: dict[str, str] = {}

    class _FakeRedis:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail

        async def get(self, key: str) -> str | None:
            if self.fail:
                raise RedisConnectionError("redis down")
            return store.get(key)

        async def set(self, key: str, val: str, nx: bool = False, ex: int | None = None) -> bool:
            if self.fail:
                raise RedisConnectionError("redis down")
            if nx and key in store:
                return False
            store[key] = val
            return True

        async def delete(self, key: str) -> int:
            if self.fail:
                raise RedisConnectionError("redis down")
            return 1 if store.pop(key, None) is not None else 0

        async def eval(self, script: str, numkeys: int, *args: object) -> object:
            if self.fail:
                raise RedisConnectionError("redis down")
            if numkeys == 1 and len(args) == 2:
                key, token = str(args[0]), str(args[1])
                if store.get(key) == token:
                    store.pop(key, None)
                    return 1
                return 0
            # Sliding-window Lua path
            limit = int(args[3])
            bucket_key = str(args[0])
            count = int(store.get(bucket_key, "0"))
            if count >= limit:
                return [0, 0, 5]
            store[bucket_key] = str(count + 1)
            return [1, limit - (count + 1), 0]

        async def aclose(self) -> None:
            store.clear()

    backend = RedisCacheBackend(_FakeRedis())

    async def _run() -> None:
        await backend.set_json("sess:1", {"ok": True})
        assert await backend.get_json("sess:1") == {"ok": True}
        tok = await backend.acquire_lock("lock:1")
        assert tok is not None
        await backend.release_lock("lock:1", tok)

        # Runtime Redis outage gracefully falls back to in-memory instead of raising 500
        degraded = RedisCacheBackend(_FakeRedis(fail=True))
        await degraded.set_json("sess:fallback", {"ok": True})
        assert await degraded.get_json("sess:fallback") == {"ok": True}

        rl_redis = SlidingWindowRateLimiter(redis_client=_FakeRedis())
        assert (await rl_redis.check("rl:1", limit=1)).allowed is True
        blocked = await rl_redis.check("rl:1", limit=1)
        assert blocked.allowed is False and blocked.retry_after == 5

        rl_down = SlidingWindowRateLimiter(redis_client=_FakeRedis(fail=True))
        assert (await rl_down.check("rl:2", limit=1)).allowed is True
        assert (await rl_down.check("rl:2", limit=1)).allowed is False
        await rl_down.close()

    asyncio.run(_run())


def test_rate_limiter_sliding_window_expiry_and_zero_limit() -> None:
    limiter = SlidingWindowRateLimiter(window_seconds=1)

    async def _run() -> None:
        zero = await limiter.check("z:u1", limit=0)
        assert zero.allowed is False
        assert (await limiter.check("upload:u1", limit=1)).allowed is True
        assert (await limiter.check("upload:u1", limit=1)).allowed is False
        await asyncio.sleep(1.05)
        assert (await limiter.check("upload:u1", limit=1)).allowed is True

    asyncio.run(_run())


def test_gateway_circuit_breaker_isolation_half_open_and_non_transient(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path).model_copy(
        update={"circuit_breaker_failures": 2, "circuit_breaker_cooldown_seconds": 1}
    )
    rate_limited_value = "mock-limit-placeholder"
    auth_error_value = "mock-auth-placeholder"
    valid_value = "mock-valid-placeholder"

    def mixed_factory(api_key: str) -> object:
        class _Models:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                if api_key == rate_limited_value:
                    raise RuntimeError("429 Resource Exhausted")
                if api_key == auth_error_value:
                    err = RuntimeError("401 Unauthorized")
                    err.status_code = 401  # type: ignore[attr-defined]
                    raise err
                return SimpleNamespace(
                    parsed=None,
                    text=f"ok:{api_key[:4]}",
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=50,
                        candidates_token_count=10,
                        cached_content_token_count=0,
                        total_token_count=60,
                    ),
                )

        return SimpleNamespace(models=_Models())

    gw = LLMGateway(settings, client_factory=mixed_factory, sleep_fn=lambda _: None)

    # Non-transient 401 never retries or trips circuit breaker
    with pytest.raises(RuntimeError, match="401"):
        gw.generate(
            user_id="u1",
            stage="test",
            contents="hi",
            header_byok_key=auth_error_value,
        )
    assert gw.validate_api_key(auth_error_value) is False
    assert gw.validate_api_key(valid_value) is True

    # Bad BYOK key trips ONLY its own BYOK bucket, leaving platform key healthy!
    with pytest.raises(UpstreamUnavailableError):
        gw.generate(
            user_id="u1",
            stage="test",
            contents="hi",
            header_byok_key=rate_limited_value,
        )
    with pytest.raises(UpstreamUnavailableError, match="circuit breaker open"):
        gw.generate(
            user_id="u1",
            stage="test",
            contents="hi",
            header_byok_key=rate_limited_value,
        )

    plat_out, _, _ = gw.generate(user_id="u2", stage="test", contents="hi")
    assert plat_out == "ok:dumm"
