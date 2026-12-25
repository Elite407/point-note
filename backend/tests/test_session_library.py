"""Sessions must survive losing the local disk when PostgreSQL is configured."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.services.session_library import PostgresSessionLibrary, create_session_library
from app.services.session_store import load_session
from tests.test_api import _build_mock_gateway, _make_note_png, _make_settings


def _instance(tmp_path: Path, name: str, url: str) -> tuple[Settings, TestClient, list]:
    """One server with its own empty disk, sharing the database and signing secret."""
    settings = _make_settings(tmp_path / name, database_url=url, allow_dev_user_header=False)
    calls: list[tuple[str, str]] = []
    app = create_app(settings, gateway=_build_mock_gateway(settings, calls))
    return settings, TestClient(app), calls


def _upload(client: TestClient) -> str:
    client.post("/api/auth/session")
    files = [("files", ("notes.png", _make_note_png(), "image/png"))]
    res = client.post("/api/sessions", files=files, data={"title": "Dual Simplex"})
    assert res.status_code == 201, res.text
    return res.json()["session_id"]


def test_local_library_is_the_default(tmp_path: Path) -> None:
    library = create_session_library(_make_settings(tmp_path))
    assert not isinstance(library, PostgresSessionLibrary)
    assert library.pull("anything") is False


def test_second_instance_restores_and_continues_a_session(tmp_path: Path, postgres_url) -> None:
    settings_a, a, _ = _instance(tmp_path, "a", postgres_url)
    session_id = _upload(a)

    settings_b, b, calls_b = _instance(tmp_path, "b", postgres_url)
    b.cookies = a.cookies
    assert [s["title"] for s in b.get("/api/sessions").json()] == ["Dual Simplex"]
    page = b.get(f"/api/sessions/{session_id}").json()["pages"][0]
    image = b.get(page["display_url"])
    assert image.status_code == 200
    assert image.content.startswith(b"\x89PNG")
    original = settings_a.sessions_dir / session_id / "page_001_hires.png"
    restored = settings_b.sessions_dir / session_id / "page_001_hires.png"
    with Image.open(original) as before, Image.open(restored) as after:
        assert before.size == after.size

    # Instance B plans and writes the walkthrough; A picks it up without paying again.
    made = b.post(f"/api/sessions/{session_id}/walkthrough")
    assert made.status_code == 200, made.text
    assert calls_b
    assert "friend_english" in a.get(f"/api/sessions/{session_id}").json()["walkthroughs"]
    stages = [e["stage"] for e in a.get(f"/api/sessions/{session_id}/trace").json()["events"]]
    assert "stage1_normalize" in stages and "stage4_synth" in stages


def test_rename_and_delete_reach_other_instances(tmp_path: Path, postgres_url) -> None:
    settings_a, a, _ = _instance(tmp_path, "a", postgres_url)
    session_id = _upload(a)
    _, b, _ = _instance(tmp_path, "b", postgres_url)
    b.cookies = a.cookies
    url = f"/api/sessions/{session_id}"

    assert b.patch(url, json={"title": "Week 5"}).status_code == 200
    assert a.get(url).json()["title"] == "Week 5"
    assert load_session(settings_a.sessions_dir, session_id).title == "Week 5"

    assert b.delete(url).status_code == 200
    assert a.get(url).status_code == 404
    assert not (settings_a.sessions_dir / session_id).exists()


def test_late_push_does_not_resurrect_a_deleted_session(tmp_path: Path, postgres_url) -> None:
    settings, client, _ = _instance(tmp_path, "a", postgres_url)
    session_id = _upload(client)
    library = create_session_library(settings)
    session_file = settings.sessions_dir / session_id / "session.json"
    body = session_file.read_text(encoding="utf-8")
    library.delete(session_id)
    session_file.parent.mkdir(parents=True)
    session_file.write_text(body, encoding="utf-8")
    library.push(session_id)
    assert library.list(client.post("/api/auth/session").json()["user_id"]) == []


def test_quota_is_shared_between_instances(tmp_path: Path, postgres_url) -> None:
    _, a, _ = _instance(tmp_path, "a", postgres_url)
    _upload(a)
    _, b, _ = _instance(tmp_path, "b", postgres_url)
    b.cookies = a.cookies
    used = a.get("/api/quota").json()["daily"]["used"]
    assert used > 0
    assert b.get("/api/quota").json()["daily"]["used"] == used


@pytest.mark.parametrize("url", ["", "postgresql://example/db"])
def test_accounts_on_vercel_need_a_database(tmp_path: Path, monkeypatch, url: str) -> None:
    monkeypatch.setenv("VERCEL", "1")
    assert _make_settings(tmp_path, database_url=url).accounts_available is bool(url)
