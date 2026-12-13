"""Settings precedence: real environment variables, then .env, then defaults (assumption A24)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

SETTINGS_VARIABLES = (
    "DATABASE_URL",
    "TEST_DATABASE_URL",
    "TENANTS_FILE",
    "LOG_LEVEL",
    "BUILD_WORKERS",
    "DB_POOL_MAX",
    "STATEMENT_TIMEOUT_MS",
    "ACTIVATION_TIMEOUT_S",
    "FAILURES_STORED_PER_CHECK",
    "HOST",
    "PORT",
)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """No setting comes from the shell running the tests."""
    for name in SETTINGS_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def dotenv(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_environment_overrides_dotenv(tmp_path: Path, env: pytest.MonkeyPatch) -> None:
    file = dotenv(tmp_path, "DATABASE_URL=postgresql://from-dotenv/db\nPORT=9001\n")
    env.setenv("DATABASE_URL", "postgresql://from-environment/db")

    settings = Settings(_env_file=file)

    assert settings.database_url == "postgresql://from-environment/db"
    assert settings.port == 9001  # only in .env, so .env fills it in


def test_defaults_apply_when_nothing_sets_a_value(tmp_path: Path, env: pytest.MonkeyPatch) -> None:
    settings = Settings(_env_file=dotenv(tmp_path, "DATABASE_URL=postgresql://x/db\n"))

    assert (settings.host, settings.port) == ("127.0.0.1", 8000)
    assert settings.log_level == "INFO"
    assert settings.statement_timeout_ms == 30_000
    assert settings.activation_timeout_s == 120.0  # under the public kit's 180 s client timeout
    assert settings.failures_stored_per_check == 10_000
    assert settings.tenants_file.name == "tenants.json"


def test_database_url_is_required(tmp_path: Path, env: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=dotenv(tmp_path, ""))


def test_log_level_is_case_insensitive_and_checked(tmp_path: Path, env: pytest.MonkeyPatch) -> None:
    file = dotenv(tmp_path, "DATABASE_URL=postgresql://x/db\n")
    env.setenv("LOG_LEVEL", "debug")
    assert Settings(_env_file=file).log_level == "DEBUG"

    env.setenv("LOG_LEVEL", "chatty")
    with pytest.raises(ValidationError, match="log_level"):
        Settings(_env_file=file)
