from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app


def test_settings_defaults_and_directories() -> None:
    settings = get_settings()
    assert settings.app_name == "PointNote"
    assert settings.min_ink_coverage == 0.85
    assert settings.max_pages_per_session == 20
    assert settings.sessions_dir.exists()


def test_health_endpoint() -> None:
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["app"] == "PointNote"
