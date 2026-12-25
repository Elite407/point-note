import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application settings loaded from backend/.env and environment variables."""

    app_name: str = "PointNote"
    debug: bool = False

    # Auth & CORS
    auth_secret: str = ""
    allow_dev_user_header: bool = False
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )
    trusted_proxies: list[str] = Field(default_factory=list)

    # Accounts (email + password always; Google needs an OAuth web client ID)
    accounts_enabled: bool = True
    google_client_id: str = ""
    account_token_ttl_seconds: int = 60 * 60 * 24 * 30
    auth_rate_limit_per_min: int = 10

    # Gemini API & BYOK encryption
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_reasoning_model: str = ""
    stage3_thinking_budget: int = 1024
    stage4_thinking_budget: int = 512
    stage5_thinking_budget: int = 1024
    synthesis_temperature: float = 0.45
    byok_encryption_key: str = ""

    # Storage paths
    data_dir: Path = BACKEND_DIR / "data"
    sessions_dir: Path = BACKEND_DIR / "data" / "sessions"
    db_path: Path = BACKEND_DIR / "data" / "app.db"

    # PostgreSQL URL for hosts without a permanent disk. Empty keeps SQLite and local files.
    database_url: str = ""

    # Stage 1 & 2 pipeline thresholds & upload safety caps
    blur_threshold: float = 80.0
    min_ink_coverage: float = 0.85
    max_pages_per_session: int = 20
    max_upload_files: int = 20
    max_file_bytes: int = 25 * 1024 * 1024
    max_total_upload_bytes: int = 50 * 1024 * 1024
    max_image_pixels: int = 40_000_000

    # Plan credit quotas
    free_daily_credits: int = 100
    free_weekly_credits: int = 400
    free_session_credits: int = 100
    free_max_pages: int = 5

    pro_daily_credits: int = 120
    pro_weekly_credits: int = 600
    pro_session_credits: int = 60

    # Redis cache & rate limiting (empty redis_url falls back to in-memory)
    redis_url: str = ""
    cache_ttl_seconds: int = 86400
    singleflight_ttl_seconds: int = 60
    singleflight_wait_seconds: float = 30.0

    # Rate limits & bulkhead / resilience controls
    upload_rate_limit_per_min: int = 3
    walkthrough_rate_limit_per_min: int = 15
    ask_rate_limit_per_min: int = 20
    validate_rate_limit_per_min: int = 10
    max_soffice_concurrent: int = 2
    soffice_timeout_seconds: int = 60
    soffice_queue_timeout_seconds: float = 30.0
    max_llm_concurrent: int = 4
    llm_max_retries: int = 2
    circuit_breaker_failures: int = 5
    circuit_breaker_cooldown_seconds: int = 30
    job_ttl_seconds: int = 3600

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def accounts_available(self) -> bool:
        """Accounts need storage that outlives the process; Vercel's /tmp does not."""
        has_permanent_storage = bool(self.database_url) or not os.environ.get("VERCEL")
        return self.accounts_enabled and has_permanent_storage

    @property
    def db_target(self) -> Path | str:
        """PostgreSQL URL when configured, otherwise the SQLite file."""
        return self.database_url or self.db_path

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
