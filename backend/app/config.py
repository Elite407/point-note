from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application settings loaded from backend/.env and environment variables."""

    app_name: str = "PointNote"
    debug: bool = True

    # Gemini API & BYOK encryption
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    byok_encryption_key: str = ""

    # Storage paths
    data_dir: Path = BACKEND_DIR / "data"
    sessions_dir: Path = BACKEND_DIR / "data" / "sessions"
    db_path: Path = BACKEND_DIR / "data" / "app.db"

    # Stage 1 & 2 pipeline thresholds
    blur_threshold: float = 80.0
    min_ink_coverage: float = 0.85
    max_pages_per_session: int = 20

    # Plan credit quotas
    free_daily_credits: int = 15
    free_weekly_credits: int = 60
    free_session_credits: int = 18
    free_max_pages: int = 5

    pro_daily_credits: int = 120
    pro_weekly_credits: int = 600
    pro_session_credits: int = 60

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def ensure_directories(self) -> None:
        """Create required runtime directories if they do not exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    settings = Settings()
    settings.ensure_directories()
    return settings
