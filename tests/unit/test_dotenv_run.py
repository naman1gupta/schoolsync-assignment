"""scripts/dotenv_run.py: .env fills gaps in the environment and never overrides it (assumption A24)."""

from __future__ import annotations

from pathlib import Path

from scripts.bench_build import service_url
from scripts.dotenv_run import environment_with_dotenv, main


def test_the_environment_wins_over_dotenv(tmp_path: Path) -> None:
    file = tmp_path / ".env"
    file.write_text("DATABASE_URL=postgresql://from-dotenv/db\nSEED_TERM=2\n", encoding="utf-8")

    env = environment_with_dotenv({"DATABASE_URL": "postgresql://from-environment/db"}, file)

    assert env["DATABASE_URL"] == "postgresql://from-environment/db"
    assert env["SEED_TERM"] == "2"


def test_a_missing_dotenv_changes_nothing(tmp_path: Path) -> None:
    assert environment_with_dotenv({"A": "1"}, tmp_path / "missing.env") == {"A": "1"}


def test_no_command_is_a_usage_error() -> None:
    assert main([]) == 2
    assert main(["--"]) == 2


def test_the_bench_finds_the_service_where_dotenv_says(tmp_path: Path) -> None:
    """make bench reads BASE_URL like the public-test runner: a .env that moves the service to another port is
    followed, and the environment still wins."""
    file = tmp_path / ".env"
    file.write_text("BASE_URL=http://localhost:8010/\n", encoding="utf-8")

    assert service_url({}, file) == "http://localhost:8010"
    assert service_url({"BASE_URL": "http://localhost:9000"}, file) == "http://localhost:9000"
    assert service_url({}, tmp_path / "missing.env") == "http://localhost:8000"
