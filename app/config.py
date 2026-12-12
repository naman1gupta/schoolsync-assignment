"""Settings, read once from the environment.

Precedence: real environment variables, then `.env` in the repository root (optional), then the defaults below.
So `DATABASE_URL=... make run` always means what it says (assumption A24).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(description="PostgreSQL URL of the database the service uses")
    test_database_url: str | None = Field(default=None, description="a database the tests may wipe")
    tenants_file: Path = Field(default=ROOT / "seed" / "tenants.json", description="API key -> school group")
    log_level: str = "INFO"
    build_workers: int = Field(default=2, ge=1, le=32, description="threads that run build jobs")
    db_pool_max: int = Field(default=10, ge=2, le=100, description="most database connections the API holds")
    statement_timeout_ms: int = Field(default=30_000, ge=0, description="per API statement; 0 = no limit")
    activation_timeout_s: float = Field(default=300.0, gt=0, description="how long activate waits for a build")
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)

    @field_validator("log_level")
    @classmethod
    def _known_log_level(cls, value: str) -> str:
        level = value.strip().upper()
        if level not in LOG_LEVELS:
            raise ValueError(f"must be one of {', '.join(LOG_LEVELS)}")
        return level


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """The process-wide settings. Tests build their own `Settings(...)` instead of calling this."""
    return Settings()
