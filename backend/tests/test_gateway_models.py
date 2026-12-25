from pathlib import Path
from types import SimpleNamespace

import pytest
from google.genai import errors, types

from app.config import Settings
from app.db import init_db
from app.services.gateway import LLMGateway, UpstreamUnavailableError


def _gateway(tmp_path: Path, generate_content) -> LLMGateway:
    settings = Settings(
        _env_file=None,
        gemini_api_key="platform-key-for-tests",
        data_dir=tmp_path,
        sessions_dir=tmp_path / "sessions",
        db_path=tmp_path / "models.db",
        llm_max_retries=2,
    )
    init_db(settings.db_path)
    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    return LLMGateway(settings, client_factory=lambda _key: client)


def _generate(gateway: LLMGateway, **kwargs: object) -> None:
    gateway.generate(user_id="u1", session_id="s1", stage="stage3_planner", contents="x", **kwargs)


@pytest.mark.parametrize(
    ("budget", "level"),
    [
        (512, types.ThinkingLevel.LOW),
        (1024, types.ThinkingLevel.MEDIUM),
        (8192, types.ThinkingLevel.HIGH),
    ],
)
def test_newer_models_get_a_thinking_level_and_no_temperature(
    tmp_path: Path, budget: int, level: types.ThinkingLevel
) -> None:
    calls: list[dict] = []

    def generate_content(**kwargs: object) -> object:
        calls.append(kwargs)
        return SimpleNamespace(text="ok", parsed=None, usage_metadata=None)

    gateway = _gateway(tmp_path, generate_content)
    _generate(gateway, model="gemini-3.5-flash-lite", temperature=0.4, thinking_budget=budget)
    _generate(gateway, model="gemini-2.5-flash", temperature=0.4, thinking_budget=budget)

    new, old = (call["config"] for call in calls)
    assert new.temperature is None
    assert new.thinking_config.thinking_level == level
    assert new.thinking_config.thinking_budget is None
    assert old.temperature == 0.4
    assert old.thinking_config.thinking_budget == budget
    assert old.thinking_config.thinking_level is None


def test_retired_model_gives_a_clear_error_without_retrying(tmp_path: Path) -> None:
    calls: list[object] = []

    def generate_content(**kwargs: object) -> object:
        calls.append(kwargs)
        raise errors.ClientError(
            404, {"error": {"code": 404, "message": "no longer available", "status": "NOT_FOUND"}}
        )

    with pytest.raises(UpstreamUnavailableError, match="AI model this site uses"):
        _generate(_gateway(tmp_path, generate_content))
    assert len(calls) == 1
