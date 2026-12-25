import json
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import get_connection, record_usage
from app.main import create_app
from app.models.schemas import SessionInfo
from app.services import accounts
from app.services.accounts import hash_password, verify_password
from app.services.auth_tokens import read_token, sign_account_token, sign_guest_token
from app.services.session_library import create_session_library
from app.services.session_store import load_session, save_session

SECRET = "test-hmac-secret-key-for-sessions"
EMAIL = "student@example.com"
PASSWORD = "correct horse battery"


@pytest.fixture(params=["sqlite", "postgres"])
def settings(tmp_path: Path, request, monkeypatch) -> Settings:
    # Full-cost hashing is covered by test_password_hash_roundtrip; the cost is stored per hash.
    monkeypatch.setattr(accounts, "_SCRYPT_N", 2**10)
    url = request.getfixturevalue("postgres_url") if request.param == "postgres" else ""
    return Settings(
        _env_file=None,
        database_url=url,
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        auth_secret=SECRET,
        google_client_id="client-id.apps.googleusercontent.com",
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "app.db",
        auth_rate_limit_per_min=50,
    )


def _google(credential: str, client_id: str) -> dict:
    claims = json.loads(credential)
    if claims.pop("bad", False):
        raise ValueError("bad signature")
    return {"email_verified": True, **claims}


@pytest.fixture
def app(settings: Settings):
    return create_app(settings, google_verifier=_google)


def _guest(app) -> tuple[TestClient, str]:
    client = TestClient(app)
    return client, client.post("/api/auth/session").json()["user_id"]


def _signup(client: TestClient, email: str = EMAIL):
    return client.post("/api/auth/signup", json={"email": email, "password": PASSWORD})


def _login(client: TestClient, password: str = PASSWORD):
    return client.post("/api/auth/login", json={"email": EMAIL, "password": password})


def _google_login(client: TestClient, **claims):
    body = json.dumps({"sub": "g-1", "email": EMAIL, "name": "Sam", **claims})
    return client.post("/api/auth/google", json={"credential": body})


def _add_note(settings: Settings, session_id: str, owner: str) -> None:
    save_session(
        settings.sessions_dir,
        SessionInfo(
            session_id=session_id,
            owner_user_id=owner,
            title="Lecture 4",
            created_at="2026-12-25T00:00:00+00:00",
        ),
    )
    create_session_library(settings).push(session_id, include_pages=True)


def _titles(client: TestClient) -> list[str]:
    return [s["title"] for s in client.get("/api/sessions").json()]


def test_password_hash_roundtrip() -> None:
    stored = hash_password(PASSWORD)
    assert PASSWORD not in stored
    assert verify_password(PASSWORD, stored)
    assert not verify_password("wrong", stored)
    assert not verify_password(PASSWORD, None)


def test_tokens_reject_tampering_and_expiry() -> None:
    token = sign_account_token("u_1", 3, SECRET, ttl_seconds=60, now=1000)
    assert read_token(token, SECRET, now=1059).token_version == 3
    assert read_token(token, SECRET, now=1060) is None
    assert read_token(token.replace("u_1.3", "u_1.4"), SECRET, now=1001) is None
    assert read_token(token, "another-secret", now=1001) is None
    assert read_token(sign_guest_token("u_1", SECRET), SECRET).is_account is False
    for junk in ("", ".", "a.b", "é.é", "a1.u_1.x.y.z"):
        assert read_token(junk, SECRET) is None


def test_signup_keeps_guest_notes_and_retires_guest_token(app, settings: Settings) -> None:
    client, guest_id = _guest(app)
    old_token = client.cookies["pn_session"]
    _add_note(settings, "note1", guest_id)

    res = _signup(client, "  Student@Example.com ")
    assert res.status_code == 201
    assert res.json()["email"] == EMAIL
    assert res.json()["user_id"] == guest_id
    assert _titles(client) == ["Lecture 4"]

    headers = {"Authorization": f"Bearer {old_token}"}
    assert TestClient(app).get("/api/sessions", headers=headers).status_code == 401


def test_signup_validation_and_duplicates(app) -> None:
    client, _ = _guest(app)
    assert _signup(client, "not-an-email").status_code == 400
    short = client.post("/api/auth/signup", json={"email": EMAIL, "password": "short"})
    assert short.status_code == 422
    assert _signup(client).status_code == 201
    other, _ = _guest(app)
    assert _signup(other).status_code == 409


def test_login_moves_guest_notes_and_usage_then_logs_out(app, settings: Settings) -> None:
    owner, account_id = _guest(app)
    _signup(owner)

    client, guest_id = _guest(app)
    _add_note(settings, "note2", guest_id)
    # Reading it first puts the guest-owned copy in the L2 cache.
    assert client.get("/api/sessions/note2").status_code == 200
    with get_connection(settings.db_target) as conn:
        record_usage(
            conn,
            user_id=guest_id,
            session_id="note2",
            stage="stage2",
            key_mode="platform",
            model="m",
            prompt_tokens=1,
            candidates_tokens=1,
            cached_tokens=0,
            credits_charged=4,
        )

    assert _login(client, "wrong password").status_code == 401
    assert _login(client).json()["user_id"] == account_id
    assert client.get("/api/sessions/note2").status_code == 200
    assert client.get("/api/quota").json()["daily"]["used"] == 4

    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/sessions").status_code == 401


def test_unknown_email_and_wrong_password_look_the_same(app) -> None:
    client, _ = _guest(app)
    unknown = _login(client)
    _signup(client)
    wrong = _login(TestClient(app), "nope")
    assert (wrong.status_code, wrong.json()) == (unknown.status_code, unknown.json())


def test_google_creates_then_reuses_account(app) -> None:
    client, guest_id = _guest(app)
    first = _google_login(client)
    assert first.status_code == 200
    assert first.json()["user_id"] == guest_id
    assert first.json()["has_google"] and not first.json()["has_password"]

    second, _ = _guest(app)
    assert _google_login(second).json()["user_id"] == guest_id
    third, _ = _guest(app)
    assert _google_login(third, sub="g-other").status_code == 409


def test_google_rejects_bad_or_unverified_credentials(app) -> None:
    client, _ = _guest(app)
    assert _google_login(client, bad=True).status_code == 401
    assert _google_login(client, email_verified=False).status_code == 401


def test_google_link_evicts_whoever_registered_the_email_first(app) -> None:
    attacker, _ = _guest(app)
    _signup(attacker)
    owner, _ = _guest(app)
    assert _google_login(owner).json()["password_removed"] is True
    assert attacker.get("/api/sessions").status_code == 401
    assert _login(TestClient(app)).status_code == 401


def test_change_password_signs_out_other_devices(app) -> None:
    client, _ = _guest(app)
    _signup(client)
    other = TestClient(app)
    _login(other)

    url = "/api/auth/password"
    wrong = {"current_password": "nope", "new_password": "a new password"}
    assert client.post(url, json=wrong).status_code == 403
    right = {"current_password": PASSWORD, "new_password": "a new password"}
    assert client.post(url, json=right).status_code == 200
    assert client.get("/api/auth/me").json()["email"] == EMAIL
    assert other.get("/api/auth/me").status_code == 401
    assert _login(other, "a new password").status_code == 200


def test_delete_account_removes_everything(app, settings: Settings) -> None:
    client, user_id = _guest(app)
    _signup(client)
    _add_note(settings, "note3", user_id)
    url = "/api/auth/delete-account"
    body = {"confirm_email": EMAIL, "password": PASSWORD}
    assert client.post(url, json={**body, "confirm_email": "x@example.com"}).status_code == 403
    assert client.post(url, json={**body, "password": "nope"}).status_code == 403
    assert client.post(url, json=body).status_code == 200

    assert not (settings.sessions_dir / "note3").exists()
    with get_connection(settings.db_target) as conn:
        for table, column in (("users", "id"), ("accounts", "user_id")):
            query = f"SELECT COUNT(*) AS n FROM {table} WHERE {column} = ?"
            assert conn.execute(query, (user_id,)).fetchone()["n"] == 0
    assert _login(client).status_code == 401


def test_rename_and_delete_session_are_owner_only(app, settings: Settings) -> None:
    client, user_id = _guest(app)
    _add_note(settings, "note4", user_id)
    stranger, _ = _guest(app)
    url = "/api/sessions/note4"
    assert stranger.patch(url, json={"title": "Mine"}).status_code == 403
    assert stranger.delete(url).status_code == 403

    assert client.patch(url, json={"title": "   "}).status_code == 400
    assert client.patch(url, json={"title": " Week 5 "}).json()["title"] == "Week 5"
    assert load_session(settings.sessions_dir, "note4").title == "Week 5"
    assert client.get(url).json()["title"] == "Week 5"
    assert client.delete(url).status_code == 200
    assert client.get(url).status_code == 404


def test_login_is_rate_limited(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"auth_rate_limit_per_min": 2}))
    client, _ = _guest(app)
    assert [_login(client).status_code for _ in range(3)] == [401, 401, 429]


def test_accounts_stay_off_without_permanent_storage(settings: Settings, monkeypatch) -> None:
    monkeypatch.setenv("VERCEL", "1")
    client, _ = _guest(create_app(settings.model_copy(update={"database_url": ""})))
    assert client.get("/api/config").json()["accounts_available"] is False
    assert _signup(client).status_code == 503
    assert client.get("/api/auth/me").json()["is_guest"] is True


def test_dev_header_cannot_impersonate_an_account(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"allow_dev_user_header": True}))
    client, user_id = _guest(app)
    _signup(client)
    res = TestClient(app).get("/api/sessions", headers={"X-User-Id": user_id})
    assert res.status_code == 401
