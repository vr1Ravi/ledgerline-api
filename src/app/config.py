from functools import lru_cache
from pathlib import Path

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

    database_url: str = f"sqlite+aiosqlite:///{BASE_DIR / 'ledger.db'}"


@lru_cache
def get_settings() -> Settings:
    """Use as a FastAPI dependency; tests override it with app.dependency_overrides."""
    return Settings()
