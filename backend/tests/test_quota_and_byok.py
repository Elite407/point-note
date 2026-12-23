import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import (
    get_connection,
    get_credit_usage,
    init_db,
    record_usage,
    set_user_plan,
    void_request_charges,
)
from app.main import create_app
from app.services.gateway import (
    LLMGateway,
    calculate_credits,
    decrypt_byok_key,
    delete_user_byok_key,
    encrypt_byok_key,
    get_saved_byok_hint,
    mask_api_key,
    save_user_byok_key,
)
from app.services.quota import (
    InvalidByokKeyError,
    PlanEntitlementError,
    QuotaExceededError,
    QuotaGuard,
)


def _runtime_byok_key() -> str:
    return f"dummy-byok-{secrets.token_hex(8)}"


def _make_settings(
    tmp_path: Path,
    *,
    gemini_key: str = "dummy-platform-key-9999",
    free_session: int = 10,
    free_daily: int = 12,
    free_weekly: int = 15,
    free_max_pages: int = 5,
    pro_session: int = 40,
    pro_daily: int = 50,
    pro_weekly: int = 80,
    max_pages: int = 20,
) -> Settings:
    return Settings(
        auth_secret=secrets.token_urlsafe(32),
        allow_dev_user_header=False,
        gemini_api_key=gemini_key,
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "app.db",
        free_session_credits=free_session,
        free_daily_credits=free_daily,
        free_weekly_credits=free_weekly,
        free_max_pages=free_max_pages,
        pro_session_credits=pro_session,
        pro_daily_credits=pro_daily,
        pro_weekly_credits=pro_weekly,
        max_pages_per_session=max_pages,
    )


def _record(
    settings: Settings,
    *,
    user_id: str,
    session_id: str | None,
    credits: int,
    created_at: datetime,
    key_mode: str = "platform",
    request_id: str | None = None,
) -> None:
    with get_connection(settings.db_path) as conn:
        record_usage(
            conn,
            user_id=user_id,
            session_id=session_id,
            request_id=request_id,
            stage="stage4_synth",
            key_mode=key_mode,
            model="gemini-2.5-flash",
            prompt_tokens=1000,
            candidates_tokens=200,
            cached_tokens=0,
            credits_charged=credits,
            created_at=created_at,
        )


def _db_files_contain_bytes(db_path: Path, needle: bytes) -> bool:
    for candidate in db_path.parent.glob(f"{db_path.name}*"):
        if candidate.is_file() and needle in candidate.read_bytes():
            return True
    return False


class TestThreeWindowQuotasAndBudget:
    def test_exact_window_boundaries_and_user_session_isolation(self, tmp_path: Path) -> None:
        settings = _make_settings(tmp_path)
        init_db(settings.db_path)
        now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        # Inside 24h & session s1
        _record(
            settings,
            user_id="alice",
            session_id="s1",
            credits=2,
            created_at=now - timedelta(hours=23, minutes=59),
        )
        # Just outside 24h, inside 7d & session s1
        _record(
            settings,
            user_id="alice",
            session_id="s1",
            credits=3,
            created_at=now - timedelta(hours=24, minutes=1),
        )
        # Just inside 7d, different session
        _record(
            settings,
            user_id="alice",
            session_id="s2",
            credits=4,
            created_at=now - timedelta(days=6, hours=23),
        )
        # Just outside 7d, same session s1 (session window has no age cutoff)
        _record(
            settings,
            user_id="alice",
            session_id="s1",
            credits=1,
            created_at=now - timedelta(days=7, minutes=1),
        )
        # BYOK row and other user must never pollute alice's platform totals
        _record(
            settings,
            user_id="alice",
            session_id="s1",
            credits=0,
            created_at=now,
            key_mode="byok",
        )
        _record(settings, user_id="bob", session_id="s1", credits=99, created_at=now)

        with get_connection(settings.db_path) as conn:
            sess_used, daily_used, weekly_used = get_credit_usage(
                conn, "alice", session_id="s1", now=now
            )
        assert sess_used == 6  # 2 + 3 + 1
        assert daily_used == 2
        assert weekly_used == 9  # 2 + 3 + 4

        # Voiding failed request clears its credits immediately
        _record(
            settings,
            user_id="alice",
            session_id="s1",
            credits=5,
            created_at=now,
            request_id="req-rollback",
        )
        with get_connection(settings.db_path) as conn:
            void_request_charges(conn, "req-rollback")
            assert get_credit_usage(conn, "alice", session_id="s1", now=now) == (6, 2, 9)

    @pytest.mark.parametrize(
        ("expected_window", "caps", "seed_rows", "request_session"),
        [
            (
                "session",
                {"free_session": 5, "free_daily": 20, "free_weekly": 40},
                [("s1", 4, timedelta(minutes=5))],
                "s1",
            ),
            (
                "daily",
                {"free_session": 20, "free_daily": 5, "free_weekly": 40},
                [("s-prev", 4, timedelta(hours=2))],
                "s-new",
            ),
            (
                "weekly",
                {"free_session": 20, "free_daily": 20, "free_weekly": 5},
                [("s-old", 4, timedelta(days=3))],
                "s-new",
            ),
        ],
    )
    def test_each_window_exhaustion_reports_exact_window(
        self,
        tmp_path: Path,
        expected_window: str,
        caps: dict[str, int],
        seed_rows: list[tuple[str, int, timedelta]],
        request_session: str,
    ) -> None:
        settings = _make_settings(tmp_path, **caps)
        guard = QuotaGuard(settings)
        now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        for sess_id, credits, age in seed_rows:
            _record(
                settings,
                user_id="u1",
                session_id=sess_id,
                credits=credits,
                created_at=now - age,
            )

        with pytest.raises(QuotaExceededError) as exc_info:
            asyncio.run(
                guard.check_and_reserve(
                    user_id="u1", session_id=request_session, estimated_credits=2, now=now
                )
            )
        assert exc_info.value.window == expected_window

        # Sub-call budget check passes with 1 remaining, fails once balance reaches 0
        guard.ensure_subcall_budget_sync(user_id="u1", session_id=request_session, now=now)
        _record(settings, user_id="u1", session_id=request_session, credits=1, created_at=now)
        with pytest.raises(QuotaExceededError) as sub_exc:
            guard.ensure_subcall_budget_sync(user_id="u1", session_id=request_session, now=now)
        assert sub_exc.value.window == expected_window


class TestAtomicReservationsAndConcurrency:
    def test_reserve_reconcile_over_spend_and_release(self, tmp_path: Path) -> None:
        settings = _make_settings(tmp_path, free_session=10, free_daily=12, free_weekly=15)
        guard = QuotaGuard(settings)
        now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        async def _run() -> None:
            res = await guard.check_and_reserve(
                user_id="u1", session_id="s1", estimated_credits=4, now=now
            )
            during = await guard.get_status(user_id="u1", session_id="s1", now=now)
            assert during.session.used == 4
            assert during.daily.used == 4
            assert during.weekly.used == 4

            # Commit 2 credits and reconcile; inflight drops by 2 so total stays 4
            _record(settings, user_id="u1", session_id="s1", credits=2, created_at=now)
            await guard.record_spend(res, 2)
            mid = await guard.get_status(user_id="u1", session_id="s1", now=now)
            assert mid.session.used == 4
            assert res.remaining_reserved == 2

            # Spend exceeding original reservation clamps remaining_reserved to 0
            _record(settings, user_id="u1", session_id="s1", credits=5, created_at=now)
            guard.record_spend_sync(res, 5)
            assert res.remaining_reserved == 0
            await guard.release(res)
            # Releasing a second time is safe and never pushes inflight negative
            await guard.release(res)
            after = await guard.get_status(user_id="u1", session_id="s1", now=now)
            assert after.session.used == 7
            assert after.session.remaining == 3

        asyncio.run(_run())

    def test_concurrent_deduction_cannot_overcommit_session_or_daily_cap(
        self, tmp_path: Path
    ) -> None:
        settings = _make_settings(tmp_path, free_session=10, free_daily=10, free_weekly=50)
        guard = QuotaGuard(settings)
        now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        async def _run() -> None:
            same_outcomes = await asyncio.gather(
                *[
                    guard.check_and_reserve(
                        user_id="u1", session_id="s1", estimated_credits=4, now=now
                    )
                    for _ in range(5)
                ],
                return_exceptions=True,
            )
            granted = [r for r in same_outcomes if not isinstance(r, BaseException)]
            denied = [r for r in same_outcomes if isinstance(r, QuotaExceededError)]
            assert len(granted) + len(denied) == len(same_outcomes)
            assert len(granted) == 2  # 2 * 4 = 8 <= 10; 3rd would need 12 > 10
            assert len(denied) == 3
            assert all(err.window == "session" for err in denied)
            for r in granted:
                await guard.release(r)

            # Across distinct sessions sharing the same user daily cap
            cross_outcomes = await asyncio.gather(
                *[
                    guard.check_and_reserve(
                        user_id="u2", session_id=f"s-{i}", estimated_credits=4, now=now
                    )
                    for i in range(4)
                ],
                return_exceptions=True,
            )
            ok_daily = [r for r in cross_outcomes if not isinstance(r, BaseException)]
            err_daily = [r for r in cross_outcomes if isinstance(r, QuotaExceededError)]
            assert len(ok_daily) + len(err_daily) == len(cross_outcomes)
            assert len(ok_daily) == 2
            assert len(err_daily) == 2
            assert all(err.window == "daily" for err in err_daily)
            for r in ok_daily:
                await guard.release(r)

            # After release, full balance is restored
            status = await guard.get_status(user_id="u2", session_id="s-0", now=now)
            assert status.daily.remaining == 10

        asyncio.run(_run())


class TestPlanEntitlementsAndByokBypass:
    def test_free_vs_pro_vs_byok_gating_and_status(self, tmp_path: Path) -> None:
        settings = _make_settings(
            tmp_path,
            free_session=2,
            free_daily=2,
            free_weekly=2,
            free_max_pages=5,
            pro_session=10,
            pro_daily=12,
            pro_weekly=20,
            max_pages=20,
        )
        guard = QuotaGuard(settings)
        now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        free_status = asyncio.run(guard.get_status(user_id="u-free", session_id="s1", now=now))
        assert free_status.allowed_tones == ["friend"]
        assert free_status.allowed_languages == ["english"]
        assert free_status.max_pages_per_session == 5

        for kwargs in (
            {"tone": "prof"},
            {"tone": "exam_cram"},
            {"language": "hinglish"},
            {"page_count": 6},
        ):
            with pytest.raises(PlanEntitlementError):
                asyncio.run(
                    guard.check_and_reserve(
                        user_id="u-free", session_id="s1", estimated_credits=1, now=now, **kwargs
                    )
                )

        # Free friend + english + 5 pages succeeds
        free_res = asyncio.run(
            guard.check_and_reserve(
                user_id="u-free",
                session_id="s1",
                estimated_credits=2,
                tone="friend",
                language="english",
                page_count=5,
                now=now,
            )
        )
        assert free_res.key_mode == "platform"
        asyncio.run(guard.release(free_res))

        # Pro unlocks all tones, languages, and up to max_pages_per_session, but caps pages/credits
        with get_connection(settings.db_path) as conn:
            set_user_plan(conn, "u-pro", "pro")
        pro_status = asyncio.run(guard.get_status(user_id="u-pro", session_id="s1", now=now))
        assert pro_status.allowed_tones == ["friend", "prof", "exam_cram"]
        assert pro_status.allowed_languages == ["english", "hinglish"]
        assert pro_status.max_pages_per_session == 20

        with pytest.raises(PlanEntitlementError):
            asyncio.run(
                guard.check_and_reserve(
                    user_id="u-pro", session_id="s1", estimated_credits=1, page_count=21, now=now
                )
            )
        with pytest.raises(QuotaExceededError) as pro_cap:
            asyncio.run(
                guard.check_and_reserve(
                    user_id="u-pro",
                    session_id="s1",
                    estimated_credits=11,
                    tone="exam_cram",
                    language="hinglish",
                    page_count=20,
                    now=now,
                )
            )
        assert pro_cap.value.window == "session"

        # Exhaust free user's platform quota completely, then verify BYOK bypasses with 0 credits
        _record(settings, user_id="u-free", session_id="s1", credits=2, created_at=now)
        byok_key = _runtime_byok_key()
        byok_status = asyncio.run(
            guard.get_status(
                user_id="u-free", session_id="s1", header_byok_key=byok_key, now=now
            )
        )
        assert byok_status.key_mode == "byok"
        assert byok_status.session.limit is None and byok_status.session.remaining is None
        assert byok_status.daily.limit is None and byok_status.weekly.limit is None
        assert byok_status.allowed_tones == ["friend", "prof", "exam_cram"]
        assert byok_status.allowed_languages == ["english", "hinglish"]

        byok_res = asyncio.run(
            guard.check_and_reserve(
                user_id="u-free",
                session_id="s1",
                estimated_credits=500,
                header_byok_key=byok_key,
                tone="prof",
                language="hinglish",
                page_count=20,
                now=now,
            )
        )
        assert byok_res.key_mode == "byok"
        assert byok_res.credits_reserved == 0
        assert byok_res.pinned_api_key == byok_key
        asyncio.run(guard.release(byok_res))

    def test_credit_formula_and_byok_validator_caching(self, tmp_path: Path) -> None:
        assert (
            calculate_credits(
                prompt_tokens=99_999,
                candidates_tokens=99_999,
                cached_tokens=1_000,
                key_mode="byok",
            )
            == 0
        )
        assert (
            calculate_credits(
                prompt_tokens=0, candidates_tokens=0, cached_tokens=0, key_mode="platform"
            )
            == 0
        )
        # (1000 - 400) + 3*200 + 0.25*400 = 600 + 600 + 100 = 1300 -> ceil(1.3) = 2
        assert (
            calculate_credits(
                prompt_tokens=1000, candidates_tokens=200, cached_tokens=400, key_mode="platform"
            )
            == 2
        )

        # Validator caches valid key, does not cache invalid key
        calls: list[str] = []
        valid_key = _runtime_byok_key()
        invalid_key = _runtime_byok_key()

        def _validator(k: str) -> bool:
            calls.append(k)
            return k == valid_key

        settings = _make_settings(tmp_path)
        guard = QuotaGuard(settings, byok_validator=_validator, byok_cache_ttl_seconds=60)
        for _ in range(2):
            asyncio.run(
                guard.check_and_reserve(
                    user_id="u1", session_id="s1", header_byok_key=valid_key
                )
            )
        assert calls == [valid_key]

        for _ in range(2):
            with pytest.raises(InvalidByokKeyError):
                asyncio.run(
                    guard.check_and_reserve(
                        user_id="u1", session_id="s1", header_byok_key=invalid_key
                    )
                )
        assert calls == [valid_key, invalid_key, invalid_key]

        # Forced BYOK mode must refuse silent fallback to platform key
        gw = LLMGateway(settings)
        with pytest.raises(RuntimeError, match="refusing fallback to platform key"):
            gw.generate(
                user_id="u1",
                stage="test",
                contents="hi",
                forced_key_mode="byok",
            )


class TestFernetMaskingAndZeroLeakage:
    def test_fernet_roundtrip_error_paths_and_corrupt_db_row(self, tmp_path: Path) -> None:
        fernet_key = Fernet.generate_key().decode("utf-8")
        other_key = Fernet.generate_key().decode("utf-8")
        raw_key = _runtime_byok_key()

        token_a = encrypt_byok_key(f"  {raw_key}  ", fernet_key)
        token_b = encrypt_byok_key(raw_key, fernet_key)
        assert token_a != token_b
        assert raw_key not in token_a
        assert decrypt_byok_key(token_a, fernet_key) == raw_key

        with pytest.raises(ValueError, match="could not be decrypted"):
            decrypt_byok_key(token_a, other_key)
        with pytest.raises(ValueError, match="could not be decrypted"):
            decrypt_byok_key(token_a[:-4] + "AAAA", fernet_key)
        with pytest.raises(ValueError, match="cannot be empty"):
            encrypt_byok_key("   ", fernet_key)
        with pytest.raises(ValueError, match="not configured"):
            encrypt_byok_key(raw_key, "   ")
        with pytest.raises(ValueError, match="invalid"):
            encrypt_byok_key(raw_key, "not-a-valid-fernet-key")

        # Corrupt stored ciphertext degrades pinned_api_key to None instead of crashing get_status
        settings = _make_settings(tmp_path)
        init_db(settings.db_path)
        with get_connection(settings.db_path) as conn:
            save_user_byok_key(
                conn,
                user_id="u-corrupt",
                raw_key=raw_key,
                encryption_key=other_key,
            )
        guard = QuotaGuard(settings)
        res = asyncio.run(
            guard.check_and_reserve(user_id="u-corrupt", session_id="s1", estimated_credits=1)
        )
        assert res.key_mode == "byok"
        assert res.pinned_api_key is None

    def test_mask_api_key_boundaries(self) -> None:
        assert mask_api_key("") == "****"
        assert mask_api_key("short") == "****"
        assert mask_api_key("dummy-0000-1111") == "****"  # 15 chars
        assert mask_api_key("dummy-0000-11112") == "dumm...1112"  # 16 chars
        assert mask_api_key("  dummy-0000-1111-2222  ") == "dumm...2222"

    def test_raw_byok_key_never_appears_in_http_responses_or_sqlite_bytes(
        self, tmp_path: Path
    ) -> None:
        settings = _make_settings(tmp_path)
        valid_byok = _runtime_byok_key()
        bad_byok = _runtime_byok_key()
        expected_hint = mask_api_key(valid_byok)

        def _fake_factory(api_key: str) -> object:
            class _FakeModels:
                @staticmethod
                def generate_content(**kwargs: object) -> object:
                    if api_key == bad_byok:
                        raise RuntimeError("401 Unauthorized")
                    return SimpleNamespace(
                        parsed=None,
                        text="OK",
                        usage_metadata=SimpleNamespace(
                            prompt_token_count=200,
                            candidates_token_count=50,
                            cached_content_token_count=0,
                            total_token_count=250,
                        ),
                    )

            return SimpleNamespace(models=_FakeModels())

        gateway = LLMGateway(settings, client_factory=_fake_factory)
        app = create_app(settings, gateway=gateway)

        with TestClient(app) as client:
            auth_resp = client.post("/api/auth/session")
            assert auth_resp.status_code == 200
            user_id = auth_resp.json()["user_id"]

            # 1. Invalid key validation returns valid=False and never echoes raw key
            bad_resp = client.post(
                "/api/byok/validate", json={"api_key": bad_byok, "save": True}
            )
            assert bad_resp.status_code == 200
            assert bad_resp.json()["valid"] is False
            assert bad_resp.json()["saved"] is False
            assert bad_byok not in bad_resp.text
            assert bad_byok not in str(bad_resp.headers)

            # 2. Valid key validation (save=True) returns masked hint only
            save_resp = client.post(
                "/api/byok/validate", json={"api_key": valid_byok, "save": True}
            )
            assert save_resp.status_code == 200
            body = save_resp.json()
            assert body["valid"] is True
            assert body["saved"] is True
            assert body["key_hint"] == expected_hint
            assert valid_byok not in save_resp.text
            assert valid_byok not in str(save_resp.headers)

            # 3. Quota endpoint reflects BYOK bypass + masked hint, never raw key
            quota_resp = client.get("/api/quota", params={"session_id": "s1"})
            assert quota_resp.status_code == 200
            q_json = quota_resp.json()
            assert q_json["key_mode"] == "byok"
            assert q_json["saved_byok_hint"] == expected_hint
            assert q_json["session"]["limit"] is None
            assert valid_byok not in quota_resp.text
            assert valid_byok not in str(quota_resp.headers)

            # 4. Header BYOK override also never echoes raw key
            hdr_resp = client.get(
                "/api/quota",
                headers={"X-User-Gemini-Key": bad_byok},
            )
            assert hdr_resp.status_code == 200
            assert bad_byok not in hdr_resp.text
            assert bad_byok not in str(hdr_resp.headers)

            # 5. Gateway call using saved BYOK charges 0 credits and stores no plaintext key
            _, usage, mode = gateway.generate(
                user_id=user_id, session_id="s1", stage="stage5_ask", contents="hi"
            )
            assert mode == "byok"
            assert usage.credits_charged == 0

            # 6. Verify DB rows and raw SQLite files (including WAL) never contain raw key
            with get_connection(settings.db_path) as conn:
                assert get_saved_byok_hint(conn, user_id) == expected_hint
                row = conn.execute(
                    "SELECT encrypted_key, key_hint FROM byok_keys WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                assert row is not None
                assert valid_byok not in row["encrypted_key"]
                assert valid_byok not in row["key_hint"]

                # Confirm ciphertext decrypts back to the original key
                assert (
                    decrypt_byok_key(row["encrypted_key"], settings.byok_encryption_key)
                    == valid_byok
                )

            assert not _db_files_contain_bytes(settings.db_path, valid_byok.encode("utf-8"))
            assert not _db_files_contain_bytes(settings.db_path, bad_byok.encode("utf-8"))

            # 7. Delete endpoint removes saved key cleanly
            del_resp = client.delete("/api/byok")
            assert del_resp.status_code == 200
            after_del = client.get("/api/quota").json()
            assert after_del["key_mode"] == "platform"
            assert after_del["saved_byok_hint"] is None

            # Also confirm helper delete is idempotent
            with get_connection(settings.db_path) as conn:
                delete_user_byok_key(conn, user_id)
                assert get_saved_byok_hint(conn, user_id) is None
