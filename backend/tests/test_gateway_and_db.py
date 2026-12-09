from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from pydantic import BaseModel

from app.config import Settings
from app.db import (
    get_connection,
    get_credit_usage,
    init_db,
    record_usage,
    void_request_charges,
)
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


class _DummyStructuredResponse(BaseModel):
    topic: str


def _make_settings(tmp_path: Path, *, gemini_key: str = "dummy-platform-key-9999") -> Settings:
    fernet_key = Fernet.generate_key().decode("utf-8")
    return Settings(
        gemini_api_key=gemini_key,
        byok_encryption_key=fernet_key,
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "test.db",
    )


def test_mask_and_fernet_roundtrip() -> None:
    raw = "dummy-test-key-1234"
    assert mask_api_key(raw) == "dumm...1234"
    assert mask_api_key("short") == "****"
    assert mask_api_key("nine12345678") == "****"  # < 16 chars masked conservatively

    fernet_key = Fernet.generate_key().decode("utf-8")
    encrypted = encrypt_byok_key(raw, fernet_key)
    assert raw not in encrypted
    assert decrypt_byok_key(encrypted, fernet_key) == raw

    with pytest.raises(ValueError, match="BYOK_ENCRYPTION_KEY"):
        encrypt_byok_key(raw, "")


def test_sqlite_byok_and_credit_windows(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    init_db(settings.db_path)
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    with get_connection(settings.db_path) as conn:
        hint = save_user_byok_key(
            conn,
            user_id="student-1",
            raw_key="dummy-user-key-7890",
            encryption_key=settings.byok_encryption_key,
        )
        assert hint == "dumm...7890"
        assert get_saved_byok_hint(conn, "student-1") == "dumm...7890"
        raw_row = conn.execute(
            "SELECT encrypted_key FROM byok_keys WHERE user_id = ?",
            ("student-1",),
        ).fetchone()
        assert raw_row is not None
        assert "dummy-user-key-7890" not in raw_row["encrypted_key"]

        # Within 24h & current session
        record_usage(
            conn,
            user_id="student-1",
            session_id="sess-a",
            stage="stage2",
            key_mode="platform",
            model="gemini-2.5-flash",
            prompt_tokens=1500,
            candidates_tokens=200,
            cached_tokens=0,
            credits_charged=3,
            created_at=now - timedelta(hours=2),
        )
        # Within 7d but outside 24h, different session
        record_usage(
            conn,
            user_id="student-1",
            session_id="sess-b",
            stage="stage4",
            key_mode="platform",
            model="gemini-2.5-flash",
            prompt_tokens=2000,
            candidates_tokens=300,
            cached_tokens=0,
            credits_charged=5,
            created_at=now - timedelta(days=3),
        )
        # Outside 7d window (should be ignored for daily & weekly)
        record_usage(
            conn,
            user_id="student-1",
            session_id="sess-old",
            stage="stage2",
            key_mode="platform",
            model="gemini-2.5-flash",
            prompt_tokens=1000,
            candidates_tokens=100,
            cached_tokens=0,
            credits_charged=10,
            created_at=now - timedelta(days=9),
        )
        # BYOK call in sess-a should never count against platform credits
        record_usage(
            conn,
            user_id="student-1",
            session_id="sess-a",
            stage="stage5",
            key_mode="byok",
            model="gemini-2.5-flash",
            prompt_tokens=4000,
            candidates_tokens=500,
            cached_tokens=0,
            credits_charged=0,
            created_at=now - timedelta(minutes=10),
        )

        session_used, daily_used, weekly_used = get_credit_usage(
            conn, "student-1", session_id="sess-a", now=now
        )
        assert session_used == 3
        assert daily_used == 3
        assert weekly_used == 8

        # Partial-failure rollback voids charges tied to request_id
        record_usage(
            conn,
            user_id="student-1",
            session_id="sess-fail",
            request_id="req-fail-1",
            stage="stage2",
            key_mode="platform",
            model="gemini-2.5-flash",
            prompt_tokens=1000,
            candidates_tokens=100,
            cached_tokens=0,
            credits_charged=4,
            created_at=now,
        )
        void_request_charges(conn, "req-fail-1")
        _, daily_after_void, _ = get_credit_usage(conn, "student-1", session_id="sess-a", now=now)
        assert daily_after_void == 3

        delete_user_byok_key(conn, "student-1")
        assert get_saved_byok_hint(conn, "student-1") is None


def test_calculate_credits() -> None:
    assert (
        calculate_credits(
            prompt_tokens=5000, candidates_tokens=1000, cached_tokens=0, key_mode="byok"
        )
        == 0
    )
    assert (
        calculate_credits(
            prompt_tokens=1200, candidates_tokens=300, cached_tokens=0, key_mode="platform"
        )
        == 3
    )


def test_gateway_routes_platform_vs_byok(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    seen_keys: list[str] = []

    def fake_client_factory(api_key: str) -> object:
        seen_keys.append(api_key)

        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                return SimpleNamespace(
                    parsed=None,
                    text='{"topic": "Dual Simplex"}',
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=1200,
                        candidates_token_count=300,
                        cached_content_token_count=0,
                        total_token_count=1500,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_client_factory)

    # 1. Platform mode
    parsed, usage, mode = gateway.generate(
        user_id="u1",
        session_id="s1",
        stage="stage3_planner",
        contents="plan",
        response_schema=_DummyStructuredResponse,
    )
    assert mode == "platform"
    assert seen_keys[-1] == "dummy-platform-key-9999"
    assert parsed.topic == "Dual Simplex"
    assert usage.credits_charged == 3

    # 2. Saved encrypted BYOK mode
    with get_connection(settings.db_path) as conn:
        save_user_byok_key(
            conn,
            user_id="u1",
            raw_key="dummy-saved-key-1111",
            encryption_key=settings.byok_encryption_key,
        )
    _, usage_saved, mode_saved = gateway.generate(
        user_id="u1",
        session_id="s1",
        stage="stage4_synth",
        contents="synth",
        response_schema=_DummyStructuredResponse,
    )
    assert mode_saved == "byok"
    assert seen_keys[-1] == "dummy-saved-key-1111"
    assert usage_saved.credits_charged == 0

    # 3. Header BYOK overrides saved key
    _, usage_hdr, mode_hdr = gateway.generate(
        user_id="u1",
        session_id="s1",
        stage="stage5_ask",
        contents="ask",
        header_byok_key="dummy-header-key-2222",
        response_schema=_DummyStructuredResponse,
    )
    assert mode_hdr == "byok"
    assert seen_keys[-1] == "dummy-header-key-2222"
    assert usage_hdr.credits_charged == 0


def test_gateway_errors_when_no_key_available(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, gemini_key="")
    gateway = LLMGateway(settings)
    with pytest.raises(RuntimeError, match="No Gemini API key available"):
        gateway.resolve_api_key(user_id="nobody")
