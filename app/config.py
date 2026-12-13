"""Settings, read once from the environment.

Precedence: real environment variables, then `.env` in the repository root (optional), then the defaults below.
So `DATABASE_URL=... make run` always means what it says (assumption A24).
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
MEMORY_SIZE = re.compile(r"[1-9][0-9]{0,6}(kB|MB|GB)")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(description="PostgreSQL URL of the database the service uses")
    test_database_url: str | None = Field(default=None, description="a database the tests may wipe")
    tenants_file: Path = Field(default=ROOT / "seed" / "tenants.json", description="API key -> school group")
    log_level: str = "INFO"
    build_workers: int = Field(default=2, ge=1, le=32, description="threads that run build jobs")
    db_pool_max: int = Field(default=10, ge=2, le=100, description="most database connections the API holds")
    statement_timeout_ms: int = Field(default=30_000, ge=0, description="per API statement; 0 = no limit")
    # 120 s stays under a typical client's timeout (the public kit's httpx client waits 180 s), so a slow build
    # answers with the 503 that asks for a retry, not a client-side timeout that says nothing.
    activation_timeout_s: float = Field(default=120.0, gt=0, description="how long activate waits for a build")
    failures_stored_per_check: int = Field(
        default=10_000, ge=0, le=10_000_000, description="the most failing values one check stores per run (A1)"
    )
    # Builds and the worker (app/services/builds.py, app/worker.py).
    build_work_mem: str = Field(default="64MB", description="work_mem for a build's transaction (sorts, hashes)")
    build_statement_timeout_ms: int = Field(default=600_000, ge=0, description="per build statement; 0 = no limit")
    job_poll_s: float = Field(default=0.2, gt=0, le=10, description="how often an idle worker looks for a job")
    job_heartbeat_s: float = Field(default=2.0, gt=0, le=60, description="how often a running job says it is alive")
    job_stale_after_s: float = Field(default=30.0, gt=0, description="a running job silent this long is re-claimed")
    job_max_attempts: int = Field(default=3, ge=1, le=10, description="claims of one job before it is failed")
    swap_lock_timeout_ms: int = Field(default=2_000, ge=1, description="how long one swap attempt waits for locks")
    swap_retries: int = Field(default=5, ge=1, le=50, description="swap attempts before the build fails")
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)

    @field_validator("build_work_mem")
    @classmethod
    def _memory_size(cls, value: str) -> str:
        size = value.strip()
        if not MEMORY_SIZE.fullmatch(size):
            raise ValueError("must be a whole number followed by kB, MB or GB, such as 64MB")
        return size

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
