from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# ledgerline-api/ (the folder holding pyproject.toml), so paths work from any working directory.
BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        env_prefix="LEDGER_",
        extra="ignore",
    )

    app_name: str = "Ledgerline API"
    debug: bool = False

    cors_origins: list[str] = ["http://localhost:3000"]

    upload_dir: Path = BASE_DIR / "uploads"
    max_upload_mb: int = 25

    # LLM: a primary model, an optional fallback, and how hard to try.
    gemini_api_key: SecretStr | None = None
    llm_model: str = "gemini-3.8-flash"
    llm_fallback_model: str | None = "gemini-3.5-flash-lite"
    llm_timeout_s: float = 60.0  # per call
    llm_max_attempts: int = 4  # per model
    llm_max_concurrent: int = 4  # calls in flight per model, across all jobs
    page_concurrency: int = 4  # pages in flight per job
    llm_prices: dict[str, tuple[int, int]] = {}
    max_cost_paise_per_document: int = 2000

    database_url: str = f"sqlite+aiosqlite:///{BASE_DIR / 'ledger.db'}"


@lru_cache
def get_settings() -> Settings:
    """Use as a FastAPI dependency; tests override it with app.dependency_overrides."""
    return Settings()
